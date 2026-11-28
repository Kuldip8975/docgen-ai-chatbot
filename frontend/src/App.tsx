import { useCallback, useEffect, useRef, useState } from 'react'
import { BarChart3, FileSearch, FolderOpen, Globe, Moon, PanelLeftOpen, Presentation, SquarePen, Sun, Wand2 } from 'lucide-react'
import { api, sendMessage, uploadLarge, type UserInfo, type FileInfo, type Message, type SessionDetail, type SessionInfo, type Step } from './api'
import { AuthScreen } from './components/AuthScreen'
import { Composer } from './components/Composer'
import { FilesPanel } from './components/FilesPanel'
import { MessageView } from './components/MessageView'
import { Sidebar } from './components/Sidebar'

const SUGGESTIONS = [
  { icon: Presentation, title: 'Deck from a report', text: 'Make a 6-slide stylish presentation from this PDF with its logo and figures, give me 2 designs.' },
  { icon: Wand2, title: 'Edit, keep the design', text: 'Update the figures for Q3 and add a bullet about the new partnership. Keep the layout exactly the same.' },
  { icon: FileSearch, title: 'Explain a document', text: 'What is in this document? Summarize it in English and Marathi.' },
  { icon: BarChart3, title: 'Ask your data', text: 'What are the top 5 regions by total revenue, and how did they change month by month?' },
  { icon: Globe, title: 'Research with sources', text: 'Research the latest trends in enterprise AI adoption and write a 1-page brief with sources.' },
]

type Theme = 'light' | 'dark'

function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => {
    const saved = localStorage.getItem('docgen-theme')
    if (saved === 'light' || saved === 'dark') return saved
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  })
  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])
  return [theme, () => setTheme((t) => {
    const next = t === 'dark' ? 'light' : 'dark'
    localStorage.setItem('docgen-theme', next)
    return next
  })]
}


export default function App() {
  const [user, setUser] = useState<UserInfo | null | undefined>(undefined)
  useTheme()  // apply the saved theme on the sign-in page too

  useEffect(() => {
    api.me().then(setUser).catch(() => setUser(null))
    const onUnauthorized = () => setUser(null)
    window.addEventListener('docgen:unauthorized', onUnauthorized)
    return () => window.removeEventListener('docgen:unauthorized', onUnauthorized)
  }, [])

  if (user === undefined) return <div className="boot"><span className="brand-logo pulse" /></div>
  if (user === null) return <AuthScreen onAuthed={setUser} />
  return <Workspace user={user} onLogout={async () => { await api.logout().catch(() => undefined); setUser(null) }} />
}

function Workspace({ user, onLogout }: { user: UserInfo; onLogout: () => void }) {
  const [sessions, setSessions] = useState<SessionInfo[]>([])
  const [activeId, setActiveId] = useState<string | null>(() => new URLSearchParams(window.location.search).get('s'))
  const [detail, setDetail] = useState<SessionDetail | null>(null)
  const [busy, setBusy] = useState(false)
  const [live, setLive] = useState<{ user?: Message; steps: Step[] } | null>(null)
  const [error, setError] = useState('')
  const [panel, setPanel] = useState(false)
  const [selectedFile, setSelectedFile] = useState<FileInfo | null>(null)
  const [prefill, setPrefill] = useState<{ text: string; nonce: number }>()
  const [sidebar, setSidebar] = useState(() => window.innerWidth > 900)
  const [theme, toggleTheme] = useTheme()
  const narrow = () => window.innerWidth <= 900
  const abortRef = useRef<AbortController | null>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  const refreshSessions = useCallback(() => api.sessions().then(setSessions).catch(() => undefined), [])

  useEffect(() => {
    refreshSessions()
  }, [refreshSessions])

  useEffect(() => {
    // keep the open chat in the URL so refresh / share returns to it
    const url = new URL(window.location.href)
    if (activeId) url.searchParams.set('s', activeId)
    else url.searchParams.delete('s')
    window.history.replaceState(null, '', url)
    if (!activeId) {
      setDetail(null)
      return
    }
    api.session(activeId).then(setDetail).catch((e) => setError(e.message))
  }, [activeId])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [detail?.messages.length, live?.steps.length])

  async function ensureSession(): Promise<string> {
    if (activeId) return activeId
    const s = await api.createSession()
    setActiveId(s.id)
    setDetail({ ...s, messages: [], files: [] })
    refreshSessions()
    return s.id
  }

  async function upload(file: File, onProgress: (fraction: number) => void) {
    const id = await ensureSession()
    const info = await uploadLarge(id, file, onProgress)
    setDetail((d) => (d && d.id === id ? { ...d, files: [...d.files, info] } : d))
    return info
  }

  // poll processing progress while any file is still being ingested
  const processing = (detail?.files ?? []).some((f) => f.status === 'queued' || f.status === 'processing')
  useEffect(() => {
    if (!processing || !detail) return
    const id = detail.id
    const timer = setInterval(() => {
      api.files(id).then((files) => setDetail((d) => (d && d.id === id ? { ...d, files } : d))).catch(() => undefined)
    }, 1500)
    return () => clearInterval(timer)
  }, [processing, detail?.id])

  async function send(text: string, files: FileInfo[]) {
    setError('')
    const id = await ensureSession()
    setBusy(true)
    const optimistic: Message = {
      id: 'pending', role: 'user', content: text, created_at: new Date().toISOString(),
      meta: { attachments: files.map((f) => f.id), attachment_files: files },
    }
    setLive({ user: optimistic, steps: [] })
    const controller = new AbortController()
    abortRef.current = controller
    try {
      await sendMessage(id, text, files.map((f) => f.id), (event) => {
        if (event.type === 'user_message') {
          setLive((l) => ({ steps: l?.steps ?? [], user: event.message }))
        } else if (event.type === 'step') {
          setLive((l) => ({ user: l?.user, steps: [...(l?.steps ?? []), { agent: event.agent, detail: event.detail, status: event.status }] }))
        } else if (event.type === 'message') {
          setLive(null)
          setDetail((d) => {
            if (!d || d.id !== id) return d
            const user = { ...optimistic }
            const newFiles = event.message.meta.artifact_files ?? []
            return { ...d, messages: [...d.messages, user, event.message], files: [...d.files, ...newFiles] }
          })
          if (event.message.meta.artifact_files?.length) setPanel(true)
        }
      }, controller.signal)
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setError((e as Error).message)
    } finally {
      setBusy(false)
      setLive(null)
      abortRef.current = null
      api.session(id).then((d) => setDetail((cur) => (cur && cur.id === id ? d : cur))).catch(() => undefined)
      refreshSessions()
    }
  }

  function openFile(f: FileInfo) {
    setSelectedFile(f)
    setPanel(true)
  }

  const messages = detail?.messages ?? []
  const empty = !messages.length && !live

  return (
    <div className="app">
      <Sidebar
        sessions={sessions}
        activeId={activeId}
        user={user}
        open={sidebar}
        onClose={() => setSidebar(false)}
        onLogout={onLogout}
        onNew={() => { setActiveId(null); setSelectedFile(null); setPanel(false); if (narrow()) setSidebar(false) }}
        onOpen={(id) => { setActiveId(id); setSelectedFile(null); if (narrow()) setSidebar(false) }}
        onRename={async (id, title) => { await api.rename(id, title); refreshSessions() }}
        onDelete={async (id) => {
          await api.deleteSession(id)
          if (id === activeId) setActiveId(null)
          refreshSessions()
        }}
      />
      <main className="main">
        <header className="topbar">
          <div className="topbar-left">
            {!sidebar && (
              <>
                <button className="icon-btn" onClick={() => setSidebar(true)} aria-label="Open sidebar" title="Open sidebar">
                  <PanelLeftOpen size={18} />
                </button>
                <button className="icon-btn" onClick={() => { setActiveId(null); setSelectedFile(null); setPanel(false) }} aria-label="New chat" title="New chat">
                  <SquarePen size={17} />
                </button>
              </>
            )}
            <span className="topbar-title">{detail?.title ?? 'DocGen AI'}</span>
          </div>
          <div className="topbar-right">
            <button className="icon-btn" onClick={toggleTheme} aria-label="Toggle dark mode" title={theme === 'dark' ? 'Light mode' : 'Dark mode'}>
              {theme === 'dark' ? <Sun size={17} /> : <Moon size={17} />}
            </button>
            <button className={`topbar-btn ${panel ? 'on' : ''}`} onClick={() => setPanel((p) => !p)} aria-expanded={panel}>
              <FolderOpen size={15} /> Files{detail?.files.length ? <span className="count">{detail.files.length}</span> : null}
            </button>
          </div>
        </header>
        {error && (
          <div className="error-bar" role="alert">
            <span>{error}</span>
            <button className="icon-btn" onClick={() => setError('')} aria-label="Dismiss">✕</button>
          </div>
        )}
        {empty ? (
          <div className="empty">
            <h1>What can I help with, {(user.name || user.email.split('@')[0]).split(' ')[0]}?</h1>
            <Composer busy={busy} onSend={send} onUpload={upload} onStop={() => abortRef.current?.abort()} prefill={prefill} liveFiles={detail?.files ?? []} />
            <div className="suggestions">
              {SUGGESTIONS.map(({ icon: Icon, title, text }) => (
                <button key={title} className="suggestion" onClick={() => setPrefill({ text, nonce: Date.now() })} title={text}>
                  <Icon size={15} /> {title}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <>
            <div className="thread">
              <div className="thread-inner">
                {messages.map((m) => (
                  <MessageView key={m.id} message={m} onOpenFile={openFile} />
                ))}
                {live?.user && <MessageView message={live.user} onOpenFile={openFile} />}
                {live && (
                  <MessageView
                    message={{ id: 'live', role: 'assistant', content: '', created_at: '', meta: {} }}
                    liveSteps={live.steps}
                    running
                    onOpenFile={openFile}
                  />
                )}
                <div ref={bottomRef} />
              </div>
            </div>
            <Composer busy={busy} onSend={send} onUpload={upload} onStop={() => abortRef.current?.abort()} prefill={prefill} liveFiles={detail?.files ?? []} />
          </>
        )}
      </main>
      {panel && (
        <FilesPanel files={detail?.files ?? []} selected={selectedFile} onSelect={setSelectedFile} onClose={() => setPanel(false)} />
      )}
    </div>
  )
}
