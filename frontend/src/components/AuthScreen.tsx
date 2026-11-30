import { useEffect, useRef, useState } from 'react'
import { CheckCircle2, Database, FileStack, Loader2, Lock, Mail, Moon, Play, ShieldCheck, Sun, User, X } from 'lucide-react'
import { api, type UserInfo } from '../api'

type GoogleId = {
  accounts: {
    id: {
      initialize: (o: { client_id: string; callback: (r: { credential: string }) => void; ux_mode?: string }) => void
      renderButton: (el: HTMLElement, o: Record<string, unknown>) => void
    }
  }
}

declare global {
  interface Window {
    google?: GoogleId
  }
}

function loadGoogleScript(): Promise<GoogleId> {
  if (window.google?.accounts) return Promise.resolve(window.google)
  return new Promise((resolve, reject) => {
    const existing = document.getElementById('google-gsi') as HTMLScriptElement | null
    const script = existing ?? Object.assign(document.createElement('script'), {
      id: 'google-gsi', src: 'https://accounts.google.com/gsi/client', async: true, defer: true,
    })
    script.addEventListener('load', () => (window.google ? resolve(window.google) : reject(new Error('Google sign-in unavailable'))))
    script.addEventListener('error', () => reject(new Error('Could not load Google sign-in')))
    if (!existing) document.head.appendChild(script)
  })
}

const DEMO_URL = '/demo.mp4'

function DemoModal({ onClose }: { onClose: () => void }) {
  const [available, setAvailable] = useState<boolean | null>(null)
  const [src, setSrc] = useState<string>('')
  useEffect(() => {
    // The static host ignores HTTP Range requests, so a streamed <video> cannot seek. The demo is small:
    // download it once and play it from memory, where seeking always works. The SPA fallback answers
    // unknown paths with index.html, so also check that a real video came back.
    let url = ''
    let cancelled = false
    fetch(DEMO_URL)
      .then(async (r) => {
        if (!r.ok || !(r.headers.get('content-type') || '').startsWith('video/')) throw new Error('no video')
        const blob = await r.blob()
        if (cancelled) return
        url = URL.createObjectURL(blob)
        setSrc(url)
        setAvailable(true)
      })
      .catch(() => !cancelled && setAvailable(false))
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => {
      cancelled = true
      if (url) URL.revokeObjectURL(url)
      window.removeEventListener('keydown', onKey)
    }
  }, [onClose])
  return (
    <div className="modal-scrim" onClick={onClose} role="dialog" aria-modal="true" aria-label="Product demo">
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <span><Play size={15} /> DocGen AI · Product demo</span>
          <button className="icon-btn" onClick={onClose} aria-label="Close demo"><X size={18} /></button>
        </div>
        {available === null && <div className="modal-empty"><Loader2 className="spin" size={22} /></div>}
        {available === true && <video className="demo-video" src={src} controls autoPlay playsInline />}
        {available === false && (
          <div className="modal-empty">
            <span className="hero-orb small"><Play size={22} /></span>
            <b>The demo video is coming soon</b>
            <span className="muted">Sign in to try every feature yourself in the meantime.</span>
          </div>
        )}
      </div>
    </div>
  )
}

function ThemeToggle() {
  const [dark, setDark] = useState(() => document.documentElement.dataset.theme === 'dark')
  return (
    <button
      type="button"
      className="theme-toggle"
      aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
      onClick={() => {
        const next = dark ? 'light' : 'dark'
        document.documentElement.dataset.theme = next
        localStorage.setItem('docgen-theme', next)
        setDark(!dark)
      }}
    >
      {dark ? <Sun size={16} /> : <Moon size={16} />}
    </button>
  )
}

const PROMPT = 'Make a 6-slide deck from this report, with its logo and figures'
const AGENTS = [
  { name: 'Supervisor', detail: 'Intent: generate · PPTX' },
  { name: 'Researcher', detail: 'Read all 48 pages of the report' },
  { name: 'Planner', detail: 'Wrote 6 slides with citations' },
  { name: 'Builder', detail: 'Theme, logo and 3 figures placed' },
  { name: 'Validator', detail: 'Layout check 100%' },
]
// timeline (ms) of one loop: type → send → agents one by one → answer → file → slide → pause
const T = { type: 1700, send: 1900, agents: 2200, step: 1150, answer: 0, file: 0, slide: 0, end: 0 }
T.answer = T.agents + AGENTS.length * T.step
T.file = T.answer + 700
T.slide = T.file + 700
T.end = T.slide + 4200
// the animation is a time-lapse: its clock shows the real duration measured for this request (~18 s)
const REAL_SECONDS = 18

function useLoopClock(): number {
  const reduce = typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const [t, setT] = useState(reduce ? T.slide + 1 : 0)
  useEffect(() => {
    if (reduce) return
    const start = performance.now()
    const id = window.setInterval(() => setT((performance.now() - start) % T.end), 80)
    return () => window.clearInterval(id)
  }, [reduce])
  return t
}

/** A 3D still of the app that plays one real request: typing, the agents, the file it produced. */
function ProductPreview() {
  const t = useLoopClock()
  const typed = PROMPT.slice(0, Math.floor((Math.min(t, T.type) / T.type) * PROMPT.length))
  const sent = t >= T.send
  const working = sent && t < T.answer
  const seconds = sent ? (Math.min(t - T.send, T.file - T.send) / (T.file - T.send)) * REAL_SECONDS : 0
  const stage = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // tilt the scene toward the pointer (parallax: nearer layers move more)
    const el = stage.current
    if (!el || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    const onMove = (e: PointerEvent) => {
      const r = el.getBoundingClientRect()
      const x = Math.max(-1, Math.min(1, (e.clientX - (r.left + r.width / 2)) / (r.width / 1.2)))
      const y = Math.max(-1, Math.min(1, (e.clientY - (r.top + r.height / 2)) / (r.height / 1.2)))
      el.style.setProperty('--mx', x.toFixed(3))
      el.style.setProperty('--my', y.toFixed(3))
    }
    const reset = () => { el.style.setProperty('--mx', '0'); el.style.setProperty('--my', '0') }
    window.addEventListener('pointermove', onMove)
    document.addEventListener('pointerleave', reset)
    return () => { window.removeEventListener('pointermove', onMove); document.removeEventListener('pointerleave', reset) }
  }, [])
  const researching = t >= T.agents + T.step && t < T.agents + 2 * T.step

  return (
    <div className="preview-stage" aria-hidden="true" ref={stage}>
      <div className="ground" />
      <div className="preview-float">
        <div className="preview-rig">
          <div className={`layer pdf-page ${researching ? 'scanning' : ''}`}>
            <span className="pdf-logo" />
            <span className="pdf-title" />
            <span className="l" style={{ width: '50%', justifySelf: 'center' }} />
            <span className="l" /><span className="l" style={{ width: '88%' }} /><span className="l" style={{ width: '94%' }} />
            <span className="pdf-fig" />
            <span className="l" /><span className="l" style={{ width: '76%' }} />
            <span className="pdf-scan" />
            <span className="pdf-label">Project_Report.pdf · 48 pages</span>
          </div>

          <div className="layer preview-window">
            <span className="pw-sheen" />
        <div className="pw-bar">
          <i /><i /><i /><span>DocGen AI</span>
          <em className={`pw-status ${working ? 'busy' : sent ? 'done' : ''}`}>
            {!sent ? 'Ready' : working ? <><Loader2 size={10} className="spin" /> Working · {seconds.toFixed(1)}s</> : <><CheckCircle2 size={10} /> Done · {seconds.toFixed(1)}s</>}
          </em>
        </div>
        <div className="pw-body">
          <div className="pw-side">
            <span className="pw-new">New chat</span>
            <span className="pw-chat on">PlaceNext deck</span>
            <span className="pw-chat">Q3 sales analysis</span>
            <span className="pw-chat">Policy summary</span>
          </div>
          <div className="pw-main">
            <div className="pw-user">
              <span className="pw-file"><b className="file-icon ext-pdf">PDF</b> Project_Report.pdf</span>
              {sent && <span className="pw-bubble pop">{PROMPT}</span>}
            </div>
            {t >= T.answer && (
              <span className="pw-trace pop"><CheckCircle2 size={11} /> Agent workflow · {AGENTS.length} agents · {AGENTS.length + 2} steps</span>
            )}
            {sent && t < T.answer && (
              <div className="pw-steps">
                {AGENTS.map((a, i) => {
                  const start = T.agents + i * T.step
                  if (t < start) return null
                  const done = t >= start + T.step
                  return (
                    <span key={a.name} className={`pw-step ${done ? 'done' : 'run'}`}>
                      {done ? <CheckCircle2 size={11} /> : <Loader2 size={11} className="spin" />}
                      <b>{a.name}</b><small>{done ? a.detail : 'working…'}</small>
                    </span>
                  )
                })}
              </div>
            )}
            {t >= T.answer && (
              <div className="pw-answer pop">
                <span className="pw-line grow" style={{ width: '92%' }} />
                <span className="pw-line grow" style={{ width: '70%', animationDelay: '.15s' }} />
              </div>
            )}
            {t >= T.file && (
              <div className="pw-artifact pop">
                <b className="file-icon ext-pptx">PPTX</b>
                <span className="pw-art-text"><b>PlaceNext_Deck.pptx</b><small><ShieldCheck size={11} /> Layout preserved 100%</small></span>
                <span className="pw-dl">Download</span>
              </div>
            )}
          </div>
        </div>
        <div className="pw-composer">
          <span>{sent ? 'Ask anything…' : typed}<i className={sent ? '' : 'caret'} /></span>
          <b className={`pw-send ${!sent && typed.length > 3 ? 'on' : ''}`}>↑</b>
        </div>
      </div>
          <div className={`layer preview-slide ${t >= T.slide ? 'show' : ''}`}>
            <div className="ps-head"><span>Placement Analytics</span><i /></div>
            <div className="ps-body">
              <span className="pw-line" style={{ width: '70%' }} />
              <span className="pw-line" style={{ width: '55%' }} />
              <span className="pw-line" style={{ width: '62%' }} />
            </div>
            <div className="ps-figure" />
          </div>
          <div className={`layer cite-chip ${t >= T.answer ? 'show' : ''}`}><b>S1</b> Figure 3.2 · page 26</div>
          <div className="layer preview-chip"><Database size={13} /> 93M rows · exact SQL answers</div>
        </div>
      </div>
    </div>
  )
}

export function AuthScreen({ onAuthed }: { onAuthed: (u: UserInfo) => void }) {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [googleId, setGoogleId] = useState<string | null>(null)
  const googleRef = useRef<HTMLDivElement>(null)
  const [demo, setDemo] = useState(false)
  const [waking, setWaking] = useState(false)

  useEffect(() => {
    api.authConfig().then((c) => setGoogleId(c.google_client_id)).catch(() => setGoogleId(null))
    // free hosting sleeps when idle: say so while the first request waits for the server to wake up
    const onWaking = () => setWaking(true)
    const onAwake = () => setWaking(false)
    window.addEventListener('docgen:waking', onWaking)
    window.addEventListener('docgen:awake', onAwake)
    return () => {
      window.removeEventListener('docgen:waking', onWaking)
      window.removeEventListener('docgen:awake', onAwake)
    }
  }, [])

  useEffect(() => {
    if (!googleId || !googleRef.current) return
    let cancelled = false
    loadGoogleScript()
      .then((g) => {
        if (cancelled || !googleRef.current) return
        g.accounts.id.initialize({
          client_id: googleId,
          callback: async ({ credential }) => {
            setError('')
            setBusy(true)
            try {
              onAuthed((await api.googleLogin(credential)).user)
            } catch (err) {
              setError((err as Error).message)
            } finally {
              setBusy(false)
            }
          },
        })
        const dark = document.documentElement.dataset.theme === 'dark' ||
          (!document.documentElement.dataset.theme && window.matchMedia('(prefers-color-scheme: dark)').matches)
        g.accounts.id.renderButton(googleRef.current, {
          theme: dark ? 'filled_black' : 'outline', size: 'large', shape: 'pill', text: 'continue_with',
          width: Math.min(googleRef.current.clientWidth || 340, 400), logo_alignment: 'center',
        })
      })
      .catch((e) => setError(e.message))
    return () => { cancelled = true }
  }, [googleId, onAuthed])

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setError('')
    setBusy(true)
    try {
      const res = mode === 'login' ? await api.login(email, password) : await api.register(email, password, name)
      onAuthed(res.user)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
      setWaking(false)
    }
  }

  return (
    <div className="auth">
      <section className="auth-hero">
        <div className="aurora" aria-hidden="true" />
        <div className="brand brand-lg hero-brand">
          <span className="brand-logo"><FileStack size={18} /></span>
          <span>DocGen <span className="brand-ai">AI</span></span>
        </div>

        <div className="hero-copy">
          <h2>Your documents,<br /><span className="gradient-text">understood and rebuilt.</span></h2>
          <p>Chat with PDFs, Word, PowerPoint, Excel and data. Create reports and decks in your own design, with every fact cited.</p>
          <button type="button" className="demo-btn" onClick={() => setDemo(true)}>
            <span className="play"><Play size={14} fill="currentColor" /></span> View demo
          </button>
        </div>

        <ProductPreview />
      </section>

      <section className="auth-side">
        <ThemeToggle />
        <form className="auth-card" onSubmit={submit}>
          <div className="brand brand-mobile">
            <span className="brand-logo"><FileStack size={16} /></span> DocGen AI
          </div>
          <div>
            <h1>{mode === 'login' ? 'Welcome back' : 'Create your account'}</h1>
            <p className="muted">{mode === 'login' ? 'Sign in to continue to your workspace.' : 'Start working with your documents in a minute.'}</p>
          </div>

          {googleId && (
            <>
              <div className="google-slot" ref={googleRef} />
              <div className="divider"><span>or continue with email</span></div>
            </>
          )}

          {mode === 'register' && (
            <label className="field">
              <span>Name</span>
              <div className="input-wrap"><User size={16} /><input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" placeholder="Your name" /></div>
            </label>
          )}
          <label className="field">
            <span>Email</span>
            <div className="input-wrap"><Mail size={16} /><input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" placeholder="you@example.com" /></div>
          </label>
          <label className="field">
            <span>Password</span>
            <div className="input-wrap">
              <Lock size={16} />
              <input type="password" required minLength={8} value={password} onChange={(e) => setPassword(e.target.value)}
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'} placeholder="At least 8 characters" />
            </div>
          </label>
          {error && <div className="error-bar" role="alert" style={{ margin: 0 }}>{error}</div>}
          {busy && waking && (
            <div className="muted" role="status" style={{ fontSize: 13, textAlign: 'center' }}>
              Waking up the server (free hosting sleeps when idle) — this can take up to a minute…
            </div>
          )}
          <button className="btn primary btn-block" type="submit" disabled={busy}>
            {busy && <Loader2 size={15} className="spin" />} {mode === 'login' ? 'Sign in' : 'Create account'}
          </button>
          <p className="switch-mode">
            {mode === 'login' ? 'New here?' : 'Already have an account?'}{' '}
            <button type="button" className="link-btn" onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setError('') }}>
              {mode === 'login' ? 'Create an account' : 'Sign in'}
            </button>
          </p>
          <button type="button" className="demo-link" onClick={() => setDemo(true)}><Play size={13} /> View demo</button>
        </form>
      </section>
      {demo && <DemoModal onClose={() => setDemo(false)} />}
    </div>
  )
}
