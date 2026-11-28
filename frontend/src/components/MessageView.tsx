import { useState } from 'react'
import { Check, Copy, Database, Download, FileSearch, Globe, ShieldCheck, ShieldAlert } from 'lucide-react'
import { api, formatBytes, type FileInfo, type Message, type Source, type Step } from '../api'
import { FileIcon, Markdown, Trace } from './bits'

export function ArtifactCard({ file, onOpen }: { file: FileInfo; onOpen: (f: FileInfo) => void }) {
  const v = file.validation
  return (
    <div className="artifact">
      <FileIcon ext={file.ext} />
      <div className="artifact-info">
        <div className="artifact-name" title={file.filename}>{file.filename}</div>
        <div className="artifact-meta">
          <span>v{file.version}</span>
          <span>{formatBytes(file.size)}</span>
          {v && (
            <span className={`badge ${v.passed ? '' : 'warn'}`} title={v.checks.map((c) => `${c.passed ? '✓' : '✗'} ${c.name}`).join('\n')}>
              {v.passed ? <ShieldCheck size={12} /> : <ShieldAlert size={12} />} Layout preserved {v.score}%
            </span>
          )}
        </div>
      </div>
      <button className="btn" onClick={() => onOpen(file)} title="Structure, layout checks and versions">
        <FileSearch size={15} /> Details
      </button>
      <a className="btn primary" href={api.downloadUrl(file.id)} download={file.filename}>
        <Download size={15} /> Download
      </a>
    </div>
  )
}

export function StatusPill({ file }: { file: FileInfo }) {
  if (!file.status || file.status === 'ready') return null
  if (file.status === 'failed') return <span className="status-pill failed" title={file.error || ''}>failed</span>
  return <span className="status-pill" title={file.stage || ''}>{file.status === 'queued' ? 'queued' : `${file.progress ?? 0}%`}</span>
}

export function FileChip({ file, onOpen }: { file: FileInfo; onOpen?: (f: FileInfo) => void }) {
  return (
    <button className="file-chip" onClick={() => onOpen?.(file)} type="button" title={file.stage || file.filename}>
      <FileIcon ext={file.ext} />
      <span className="name">{file.filename}</span>
      <StatusPill file={file} />
    </button>
  )
}

function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  return (
    <button
      className="icon-btn"
      aria-label="Copy answer"
      title={done ? 'Copied' : 'Copy'}
      onClick={() => navigator.clipboard.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) })}
    >
      {done ? <Check size={14} /> : <Copy size={14} />}
    </button>
  )
}

// one chip per file/page: several passages of the same PDF share it ("1, 2, 5")
function groupSources(sources: Source[]) {
  const groups: { key: string; title: string; url?: string; ids: string[]; snippet?: string }[] = []
  for (const s of sources) {
    const key = s.type === 'web' && s.url ? s.url : `file:${s.file_id || s.title}`
    const g = groups.find((x) => x.key === key)
    if (g) g.ids.push(s.id.slice(1))
    else groups.push({ key, title: s.title || s.url || 'source', url: s.type === 'web' ? s.url : undefined, ids: [s.id.slice(1)], snippet: s.snippet })
  }
  return groups
}

// [1,2,3,5] -> "1–3, 5"
function ranges(ids: string[]): string {
  const n = ids.map(Number).sort((a, b) => a - b)
  const out: string[] = []
  for (let i = 0; i < n.length; i++) {
    let j = i
    while (j + 1 < n.length && n[j + 1] === n[j] + 1) j++
    out.push(j > i + 1 ? `${n[i]}–${n[j]}` : j === i + 1 ? `${n[i]}, ${n[j]}` : `${n[i]}`)
    i = j
  }
  return out.join(', ')
}

function fmt(v: unknown): string {
  if (typeof v === 'number') return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 2 })
  return v == null ? '' : String(v)
}

function SqlSource({ source }: { source: Source }) {
  return (
    <details className="sql-box">
      <summary>
        <Database size={13} /> [{source.id.slice(1)}] {source.title} · {source.row_count} row(s) · {source.elapsed_ms} ms · view SQL & result
      </summary>
      <pre>{source.sql}</pre>
      {!!source.columns?.length && (
        <div className="result">
          <table className="mini-table">
            <thead>
              <tr>{source.columns.map((c) => <th key={c}>{c}</th>)}</tr>
            </thead>
            <tbody>
              {(source.rows || []).slice(0, 50).map((r, i) => (
                <tr key={i}>{r.map((v, j) => <td key={j}>{fmt(v)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  )
}

export function MessageView({
  message,
  liveSteps,
  running,
  onOpenFile,
}: {
  message: Message
  liveSteps?: Step[]
  running?: boolean
  onOpenFile: (f: FileInfo) => void
}) {
  if (message.role === 'user') {
    return (
      <div className="msg-user">
        {!!message.meta.attachment_files?.length && (
          <div className="cards">
            {message.meta.attachment_files.map((f) => (
              <FileChip key={f.id} file={f} onOpen={onOpenFile} />
            ))}
          </div>
        )}
        <div className="bubble">{message.content}</div>
      </div>
    )
  }
  const sources = message.meta.sources || []
  const steps = liveSteps ?? message.meta.trace ?? []
  return (
    <div className="msg-assistant">
      <div className="assistant-body">
        <Trace steps={steps} running={!!running} />
        {message.content && <Markdown text={message.content} sources={sources} />}
        {!!message.meta.artifact_files?.length && (
          <div className="cards">
            {message.meta.artifact_files.map((f) => (
              <ArtifactCard key={f.id} file={f} onOpen={onOpenFile} />
            ))}
          </div>
        )}
        {sources.filter((s) => s.type === 'data').map((s) => <SqlSource key={s.id} source={s} />)}
        {!!sources.filter((s) => s.type !== 'data').length && (
          <div className="sources">
            {groupSources(sources.filter((s) => s.type !== 'data')).map((g) =>
              g.url ? (
                <a key={g.key} className="source" href={g.url} target="_blank" rel="noreferrer noopener" title={g.snippet}>
                  <b>{ranges(g.ids)}</b>
                  <Globe size={12} />
                  <span>{g.title}</span>
                </a>
              ) : (
                <span key={g.key} className="source" title={g.snippet}>
                  <b>{ranges(g.ids)}</b>
                  <FileSearch size={12} />
                  <span>{g.title}</span>
                </span>
              ),
            )}
          </div>
        )}
        {message.content && !running && (
          <div className="msg-actions">
            <CopyButton text={message.content} />
          </div>
        )}
      </div>
    </div>
  )
}
