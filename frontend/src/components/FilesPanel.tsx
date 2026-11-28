import { useEffect, useState, type ReactNode } from 'react'
import { ArrowLeft, CheckCircle2, Download, Loader2, X, XCircle } from 'lucide-react'
import { api, formatBytes, type FileInfo } from '../api'
import { FileIcon } from './bits'

type Detail = FileInfo & { analysis: Record<string, any> | null }

function Swatches({ colors }: { colors: string[] }) {
  const hex = colors.filter((c) => /^#[0-9a-f]{6}$/i.test(c))
  if (!hex.length) return <span className="muted">—</span>
  return (
    <div className="swatches">
      {hex.map((c) => (
        <span key={c} className="swatch">
          <i style={{ background: c }} />
          {c}
        </span>
      ))}
    </div>
  )
}

function Row({ k, v }: { k: string; v: ReactNode }) {
  return (
    <>
      <dt>{k}</dt>
      <dd>{v ?? '—'}</dd>
    </>
  )
}

function DocxDetails({ a }: { a: Record<string, any> }) {
  const ps = a.page_setup?.[0] || {}
  const m = ps.margins_cm || {}
  return (
    <>
      <div className="section-title">Page layout</div>
      <dl className="kv">
        <Row k="Page" v={`${ps.page_width_cm} × ${ps.page_height_cm} cm, ${ps.orientation}`} />
        <Row k="Margins" v={`T ${m.top} · B ${m.bottom} · L ${m.left} · R ${m.right} cm`} />
        <Row k="Header / footer" v={`${m.header} / ${m.footer} cm from edge`} />
        <Row k="Sections" v={a.summary?.sections} />
      </dl>
      <div className="section-title">Headers & footers</div>
      <dl className="kv">
        {(a.headers_footers || []).map((h: any, i: number) => (
          <Row key={i} k={h.kind.replace(/_/g, ' ')} v={`${h.text || '(no text)'}${h.images.length ? ` · ${h.images.length} image(s)` : ''}`} />
        ))}
      </dl>
      <div className="section-title">Typography & colors</div>
      <dl className="kv">
        <Row k="Fonts" v={Object.keys(a.fonts_used || {}).join(', ') || `${a.theme?.body_font} (theme)`} />
        <Row k="Theme fonts" v={`${a.theme?.heading_font} / ${a.theme?.body_font}`} />
        <Row k="Text colors" v={<Swatches colors={Object.keys(a.colors_used || {})} />} />
        <Row k="Styles used" v={Object.keys(a.styles || {}).join(', ')} />
      </dl>
      <div className="section-title">Images & logos</div>
      {(a.images || []).length ? (
        <table className="mini-table">
          <tbody>
            {a.images.map((img: any, i: number) => (
              <tr key={i}>
                <td>{img.location}</td>
                <td>{img.placement}</td>
                <td>{img.width_cm} × {img.height_cm} cm</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <span className="muted">No images</span>
      )}
      <div className="section-title">Content</div>
      <dl className="kv">
        <Row k="Paragraphs" v={a.summary?.paragraphs} />
        <Row k="Headings" v={a.summary?.headings} />
        <Row k="Tables" v={(a.blocks || []).filter((b: any) => b.type === 'table').map((t: any) => `${t.rows}×${t.cols}${t.header_shading ? ` (header #${t.header_shading})` : ''}`).join(', ') || 0} />
      </dl>
    </>
  )
}

function PptxDetails({ a }: { a: Record<string, any> }) {
  return (
    <>
      <div className="section-title">Deck</div>
      <dl className="kv">
        <Row k="Slide size" v={`${a.slide_size_cm.width} × ${a.slide_size_cm.height} cm`} />
        <Row k="Slides" v={a.summary.slides} />
        <Row k="Theme fonts" v={`${a.theme?.heading_font} / ${a.theme?.body_font}`} />
        <Row k="Theme colors" v={<Swatches colors={Object.values(a.theme?.colors || {}) as string[]} />} />
        <Row k="Fonts used" v={Object.keys(a.fonts_used || {}).join(', ')} />
      </dl>
      <div className="section-title">Slide masters</div>
      {(a.masters || []).map((m: any) => (
        <dl className="kv" key={m.index}>
          <Row k="Layouts" v={m.layouts.map((l: any) => l.name).join(', ')} />
          <Row k="Master graphics" v={m.decorations.map((d: any) => `${d.kind} ${d.name} @ (${d.left_cm}, ${d.top_cm}) cm`).join('; ') || 'none'} />
        </dl>
      ))}
      <div className="section-title">Slides</div>
      <table className="mini-table">
        <tbody>
          {a.slides.map((s: any) => (
            <tr key={s.number}>
              <td>{s.number}</td>
              <td>{s.title || '(untitled)'}</td>
              <td>{s.layout}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}

function XlsxDetails({ a }: { a: Record<string, any> }) {
  return (
    <>
      {a.sheets.map((s: any) => (
        <div key={s.name}>
          <div className="section-title">Sheet · {s.name}</div>
          <dl className="kv">
            <Row k="Used range" v={s.dimensions} />
            <Row k="Header row" v={s.header_row ? `${s.header_row}: ${s.headers.filter(Boolean).join(', ')}` : '—'} />
            <Row k="Header style" v={s.header_style ? `${s.header_style.font.name}, ${s.header_style.font.bold ? 'bold' : 'regular'}, fill ${s.header_style.fill || 'none'}` : '—'} />
            <Row k="Number formats" v={s.data_style?.number_format} />
            <Row k="Column widths" v={Object.entries(s.column_widths).map(([k, v]) => `${k}:${v}`).join(' ')} />
            <Row k="Merged cells" v={s.merged_cells.join(', ') || 'none'} />
            <Row k="Freeze panes" v={s.freeze_panes || 'none'} />
            <Row k="Formulas" v={s.formula_count} />
            <Row k="Cond. formatting" v={s.conditional_formatting.map((c: any) => `${c.range} (${c.rules.join(', ')})`).join('; ') || 'none'} />
            <Row k="Images / charts" v={`${s.images.length} / ${s.charts}`} />
          </dl>
        </div>
      ))}
    </>
  )
}

function FileDetail({ file, onBack }: { file: FileInfo; onBack: () => void }) {
  const [detail, setDetail] = useState<Detail | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    setDetail(null)
    api.file(file.id).then(setDetail).catch((e) => setError(e.message))
  }, [file.id])
  const a = detail?.analysis
  const v = detail?.validation
  return (
    <div className="panel-body">
      <button className="btn" onClick={onBack} style={{ justifySelf: 'start' }}>
        <ArrowLeft size={14} /> All files
      </button>
      <div className="file-row" style={{ cursor: 'default' }}>
        <FileIcon ext={file.ext} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontWeight: 600, overflowWrap: 'anywhere' }}>{file.filename}</div>
          <div className="meta">
            {file.kind === 'upload' ? 'Uploaded' : 'Generated'} · v{file.version} · {formatBytes(file.size)} · {file.indexed_chunks} chunks indexed
          </div>
        </div>
        <a className="btn primary" href={api.downloadUrl(file.id)} download={file.filename} aria-label="Download">
          <Download size={14} />
        </a>
      </div>
      {error && <div className="muted">{error}</div>}
      {detail?.status === 'failed' && <div className="error-bar" style={{ margin: 0 }}>{detail.error}</div>}
      {!!detail?.datasets?.length && (
        <>
          <div className="section-title">Queryable tables (DuckDB)</div>
          <table className="mini-table">
            <thead><tr><th>Table</th><th>Rows</th><th>Columns</th></tr></thead>
            <tbody>
              {detail.datasets.map((d) => (
                <tr key={d.table}><td>{d.table}{d.sheet ? ` (${d.sheet})` : ''}</td><td>{d.rows.toLocaleString()}</td><td>{d.columns}</td></tr>
              ))}
            </tbody>
          </table>
          <div className="muted">Ask questions like "total revenue by region" — they run as SQL over all rows.</div>
        </>
      )}
      {!detail && !error && <Loader2 className="spin" size={18} />}
      {v && (
        <>
          <div className="section-title">Layout validation · {v.score}%</div>
          <div className="checks">
            {v.checks.map((c) => (
              <div className="check" key={c.name}>
                {c.passed ? <CheckCircle2 size={15} color="var(--accent)" /> : <XCircle size={15} color="var(--danger)" />}
                <span>
                  {c.name}
                  {c.detail && <small>{c.detail}</small>}
                </span>
              </div>
            ))}
            {v.warnings.map((w) => (
              <div className="check" key={w}>
                <span>⚠️</span>
                <span>{w}</span>
              </div>
            ))}
          </div>
        </>
      )}
      {a && a.file_type === 'docx' && <DocxDetails a={a} />}
      {a && a.file_type === 'pptx' && <PptxDetails a={a} />}
      {a && a.file_type === 'xlsx' && <XlsxDetails a={a} />}
      {a && !['docx', 'pptx', 'xlsx'].includes(a.file_type) && <div className="muted">Knowledge file — used for answers and citations.</div>}
    </div>
  )
}

export function FilesPanel({
  files,
  selected,
  onSelect,
  onClose,
}: {
  files: FileInfo[]
  selected: FileInfo | null
  onSelect: (f: FileInfo | null) => void
  onClose: () => void
}) {
  // group versions under their root file (lineage)
  const byId = new Map(files.map((f) => [f.id, f]))
  const rootOf = (f: FileInfo): string => {
    let cur = f
    const seen = new Set<string>()
    while (cur.parent_id && byId.has(cur.parent_id) && !seen.has(cur.id)) {
      seen.add(cur.id)
      cur = byId.get(cur.parent_id)!
    }
    return cur.id
  }
  const roots = files.filter((f) => !f.parent_id || !byId.has(f.parent_id))
  return (
    <aside className="panel" aria-label="Files">
      <div className="panel-head">
        <span>Files in this chat</span>
        <button className="icon-btn" onClick={onClose} aria-label="Close panel">
          <X size={16} />
        </button>
      </div>
      {selected ? (
        <FileDetail file={selected} onBack={() => onSelect(null)} />
      ) : (
        <div className="panel-body">
          {!files.length && <div className="muted">No files yet. Attach a DOCX, PPTX or XLSX template, or knowledge files (PDF, TXT, MD, CSV).</div>}
          {roots.map((root) => (
            <div className="file-tree" key={root.id}>
              {[root, ...files.filter((f) => f.id !== root.id && rootOf(f) === root.id)].map((f) => (
                <button key={f.id} className={`file-row ${f.id === root.id ? '' : 'child'}`} onClick={() => onSelect(f)}>
                  <FileIcon ext={f.ext} />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{f.filename}</div>
                    <div className="meta">
                      {f.status === 'failed' ? `Failed: ${f.error ?? ''}` :
                        f.status && f.status !== 'ready' ? `${f.stage ?? 'Processing'}` :
                        <>
                          {f.kind === 'upload' ? `Uploaded · ${formatBytes(f.size)}` : f.version > 1 ? `Edited · v${f.version}` : 'Generated'}
                          {f.validation ? ` · layout ${f.validation.score}%` : ''}
                          {f.datasets?.length ? ` · ${f.datasets.reduce((n, d) => n + d.rows, 0).toLocaleString()} rows` : ''}
                        </>}
                    </div>
                    {f.status && f.status !== 'ready' && f.status !== 'failed' && (
                      <div className="bar"><i style={{ width: `${f.progress ?? 0}%` }} /></div>
                    )}
                  </div>
                </button>
              ))}
            </div>
          ))}
        </div>
      )}
    </aside>
  )
}
