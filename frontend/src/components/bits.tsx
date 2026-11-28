import { Children, ReactNode, cloneElement, isValidElement } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { AlertTriangle, CheckCircle2, Circle, Loader2, RotateCcw, XCircle } from 'lucide-react'
import type { Source, Step } from '../api'

export function FileIcon({ ext }: { ext: string }) {
  return <span className={`file-icon ext-${ext}`}>{ext.toUpperCase()}</span>
}

// [S1] plus the full-width variants some models emit (【S1】, ［S1］)
const CITE = /[[【［]S(\d+)[\]】］]/g

function citeText(text: string, sources: Source[]): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  for (const m of text.matchAll(CITE)) {
    if (m.index! > last) out.push(text.slice(last, m.index))
    const src = sources.find((s) => s.id === `S${m[1]}`)
    out.push(
      <button key={`${m.index}-${m[1]}`} className="cite" type="button" aria-label={`Source ${m[1]}`}>
        {m[1]}
        {src && (
          <span className="cite-pop" role="tooltip">
            <b>{src.title || src.url}</b>
            {src.type === 'web' ? ' · web' : ' · your file'}
            <br />
            {src.snippet}
          </span>
        )}
      </button>,
    )
    last = m.index! + m[0].length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

function withCitations(children: ReactNode, sources: Source[]): ReactNode {
  return Children.map(children, (child) => {
    if (typeof child === 'string') return citeText(child, sources)
    if (isValidElement<{ children?: ReactNode }>(child) && child.props.children) {
      return cloneElement(child, undefined, withCitations(child.props.children, sources))
    }
    return child
  })
}

export function Markdown({ text, sources = [] }: { text: string; sources?: Source[] }) {
  const wrap = (Tag: keyof JSX.IntrinsicElements) =>
    function Wrapped({ children }: { children?: ReactNode }) {
      return <Tag>{withCitations(children, sources)}</Tag>
    }
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          p: wrap('p'),
          li: wrap('li'),
          td: wrap('td'),
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noreferrer noopener">
              {children}
            </a>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
}

function StepIcon({ status, running }: { status?: string; running: boolean }) {
  if (running) return <Loader2 size={15} className="spin" />
  if (status === 'error') return <XCircle size={15} className="error" />
  if (status === 'retry') return <RotateCcw size={15} className="retry" />
  if (status === 'warn') return <AlertTriangle size={15} className="warn" />
  return <CheckCircle2 size={15} className="ok" />
}

export function Trace({ steps, running }: { steps: Step[]; running: boolean }) {
  if (!steps.length && !running) return null
  const agents = new Set(steps.map((s) => s.agent)).size
  return (
    <details className="trace" open={running}>
      <summary>
        {running ? <Loader2 size={14} className="spin" /> : <Circle size={10} />}
        {running ? `Working… ${steps.length ? steps[steps.length - 1].agent : 'Supervisor'}` : `Agent workflow · ${agents} agents · ${steps.length} steps`}
      </summary>
      <div className="steps">
        {steps.map((s, i) => (
          <div className="step" key={i}>
            <StepIcon status={s.status} running={false} />
            <span className="step-agent">{s.agent}</span>
            <span className="step-detail">{s.detail}</span>
          </div>
        ))}
        {running && (
          <div className="step">
            <StepIcon running />
            <span className="step-agent">…</span>
            <span className="step-detail">thinking</span>
          </div>
        )}
      </div>
    </details>
  )
}
