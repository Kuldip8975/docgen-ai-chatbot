import { useEffect, useRef, useState } from 'react'
import { ArrowUp, Loader2, Paperclip, Square, X } from 'lucide-react'
import { formatBytes, type FileInfo } from '../api'
import { FileIcon } from './bits'
import { StatusPill } from './MessageView'

export type Pending = { key: string; name: string; size: number; status: 'uploading' | 'ready' | 'error'; progress: number; file?: FileInfo; error?: string }

const ACCEPT = '.docx,.pptx,.xlsx,.pdf,.txt,.md,.csv,.tsv,.json,.jsonl,.parquet'

export function Composer({
  busy,
  onSend,
  onUpload,
  onStop,
  prefill,
  liveFiles = [],
}: {
  busy: boolean
  onSend: (text: string, files: FileInfo[]) => void
  onUpload: (file: File, onProgress: (fraction: number) => void) => Promise<FileInfo>
  onStop: () => void
  prefill?: { text: string; nonce: number }
  liveFiles?: FileInfo[]
}) {
  const [text, setText] = useState('')
  const [pending, setPending] = useState<Pending[]>([])
  const [drag, setDrag] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const areaRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (prefill) {
      setText(prefill.text)
      areaRef.current?.focus()
    }
  }, [prefill])

  useEffect(() => {
    const el = areaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`
  }, [text])

  async function addFiles(list: FileList | File[]) {
    const files = Array.from(list)
    if (!files.length) return
    const items = files.map((f) => ({ key: `${f.name}-${f.size}-${Math.random()}`, name: f.name, file: f }))
    setPending((p) => [...p, ...items.map(({ key, name, file }) => ({ key, name, size: file.size, progress: 0, status: 'uploading' as const }))])
    const update = (key: string, patch: Partial<Pending>) => setPending((p) => p.map((x) => (x.key === key ? { ...x, ...patch } : x)))
    await Promise.all(
      items.map(async ({ key, file }) => {
        try {
          const info = await onUpload(file, (fraction) => update(key, { progress: fraction }))
          update(key, { status: 'ready', file: info, progress: 1 })
        } catch (e) {
          update(key, { status: 'error', error: (e as Error).message })
        }
      }),
    )
  }

  const uploading = pending.some((p) => p.status === 'uploading')
  const ready = pending.filter((p) => p.status === 'ready' && p.file).map((p) => p.file!)

  function submit() {
    const value = text.trim()
    if (!value || busy || uploading) return
    onSend(value, ready)
    setText('')
    setPending([])
  }

  return (
    <div className="composer-wrap">
      <div
        className={`composer ${drag ? 'drag' : ''}`}
        onDragOver={(e) => {
          e.preventDefault()
          setDrag(true)
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDrag(false)
          addFiles(e.dataTransfer.files)
        }}
      >
        {!!pending.length && (
          <div className="composer-files">
            {pending.map((p) => (
              <span key={p.key} className="file-chip" title={p.error || p.name}>
                {p.status === 'uploading' ? <Loader2 size={16} className="spin" /> : <FileIcon ext={p.name.split('.').pop()?.toLowerCase() || 'txt'} />}
                {p.file && (() => {
                  const live = liveFiles.find((f) => f.id === p.file!.id) ?? p.file
                  return <StatusPill file={live} />
                })()}
                <span className="name" style={p.status === 'error' ? { color: 'var(--danger)' } : undefined}>
                  {p.status === 'error' ? `${p.name} — ${p.error}` : p.name}
                  {p.status === 'uploading' && (
                    <span className="chip-progress">
                      <i style={{ width: `${Math.round(p.progress * 100)}%` }} />
                      <small>{formatBytes(p.size * p.progress)} / {formatBytes(p.size)}</small>
                    </span>
                  )}
                </span>
                <button className="icon-btn" aria-label={`Remove ${p.name}`} onClick={() => setPending((all) => all.filter((x) => x.key !== p.key))}>
                  <X size={13} />
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="composer-row">
          <button className="round-btn" onClick={() => inputRef.current?.click()} aria-label="Attach files" title="Attach DOCX, PPTX, XLSX, PDF, TXT, MD or CSV">
            <Paperclip size={19} />
          </button>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={ACCEPT}
            hidden
            onChange={(e) => {
              if (e.target.files) addFiles(e.target.files)
              e.target.value = ''
            }}
          />
          <textarea
            ref={areaRef}
            rows={1}
            value={text}
            placeholder="Ask anything"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                submit()
              }
            }}
          />
          {busy ? (
            <button className="round-btn send-btn" onClick={onStop} aria-label="Stop">
              <Square size={14} fill="currentColor" />
            </button>
          ) : (
            <button className="round-btn send-btn" onClick={submit} disabled={!text.trim() || uploading} aria-label="Send">
              <ArrowUp size={19} />
            </button>
          )}
        </div>
      </div>
      <div className="hint">DocGen AI can make mistakes. Check the cited sources for important facts.</div>
    </div>
  )
}
