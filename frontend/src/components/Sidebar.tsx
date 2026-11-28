import { useMemo, useState } from 'react'
import { Check, FileStack, LogOut, PanelLeftClose, Pencil, Search, SquarePen, Trash2, X } from 'lucide-react'
import type { SessionInfo, UserInfo } from '../api'

function groupLabel(iso: string): string {
  const day = 24 * 3600 * 1000
  const d = new Date(iso)
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const diff = today.getTime() - new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  if (diff <= 0) return 'Today'
  if (diff <= day) return 'Yesterday'
  if (diff <= 7 * day) return 'Previous 7 days'
  if (diff <= 30 * day) return 'Previous 30 days'
  return 'Older'
}

export function Sidebar({
  sessions,
  activeId,
  user,
  open,
  onClose,
  onLogout,
  onNew,
  onOpen,
  onRename,
  onDelete,
}: {
  sessions: SessionInfo[]
  activeId: string | null
  user: UserInfo
  open: boolean
  onClose: () => void
  onLogout: () => void
  onNew: () => void
  onOpen: (id: string) => void
  onRename: (id: string, title: string) => void
  onDelete: (id: string) => void
}) {
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [query, setQuery] = useState('')
  const [confirm, setConfirm] = useState<string | null>(null)

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase()
    const out: [string, SessionInfo[]][] = []
    for (const s of sessions) {
      if (q && !s.title.toLowerCase().includes(q)) continue
      const label = groupLabel(s.updated_at || s.created_at)
      const last = out[out.length - 1]
      if (last && last[0] === label) last[1].push(s)
      else out.push([label, [s]])
    }
    return out
  }, [sessions, query])

  const initial = (user.name || user.email)[0]?.toUpperCase() ?? '?'

  return (
    <>
      {open && <div className="scrim" onClick={onClose} aria-hidden="true" />}
      <nav className={`sidebar ${open ? 'open' : 'closed'}`} aria-label="Chats">
        <div className="sidebar-top">
          <div className="brand-row">
            <button className="icon-btn" onClick={onClose} aria-label="Close sidebar" title="Close sidebar">
              <PanelLeftClose size={19} />
            </button>
            <button className="icon-btn" onClick={onNew} aria-label="New chat" title="New chat">
              <SquarePen size={18} />
            </button>
          </div>
          <button className="new-chat" onClick={onNew}>
            <span className="brand-logo sm"><FileStack size={13} /></span> DocGen AI
          </button>
          <div className="search">
            <Search size={14} />
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search chats" aria-label="Search chats" />
            {query && <button className="icon-btn" onClick={() => setQuery('')} aria-label="Clear search"><X size={12} /></button>}
          </div>
        </div>

        <div className="sessions">
          {!sessions.length && <div className="sessions-empty">Your chats will appear here.</div>}
          {!!sessions.length && !groups.length && <div className="sessions-empty">No chats match “{query}”.</div>}
          {groups.map(([label, items]) => (
            <div key={label} className="session-group">
              <div className="sessions-label">{label}</div>
              {items.map((s) => (
                <div key={s.id} className={`session ${s.id === activeId ? 'active' : ''}`}>
                  {editing === s.id ? (
                    <>
                      <input
                        className="session-rename"
                        autoFocus
                        value={draft}
                        onChange={(e) => setDraft(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') { onRename(s.id, draft); setEditing(null) }
                          if (e.key === 'Escape') setEditing(null)
                        }}
                      />
                      <button className="icon-btn" aria-label="Save name" onClick={() => { onRename(s.id, draft); setEditing(null) }}>
                        <Check size={14} />
                      </button>
                    </>
                  ) : confirm === s.id ? (
                    <>
                      <span className="session-title confirm-text">Delete this chat?</span>
                      <button className="icon-btn danger" aria-label="Confirm delete" onClick={() => { onDelete(s.id); setConfirm(null) }}>
                        <Check size={14} />
                      </button>
                      <button className="icon-btn" aria-label="Cancel" onClick={() => setConfirm(null)}><X size={14} /></button>
                    </>
                  ) : (
                    <>
                      <button className="session-title" onClick={() => onOpen(s.id)} title={s.title}>{s.title}</button>
                      <span className="session-actions">
                        <button className="icon-btn" aria-label="Rename chat" title="Rename" onClick={() => { setEditing(s.id); setDraft(s.title) }}>
                          <Pencil size={13} />
                        </button>
                        <button className="icon-btn" aria-label="Delete chat" title="Delete" onClick={() => setConfirm(s.id)}>
                          <Trash2 size={13} />
                        </button>
                      </span>
                    </>
                  )}
                </div>
              ))}
            </div>
          ))}
        </div>

        <div className="sidebar-foot">
          <div className="user-row">
            <span className="avatar-sm">{initial}</span>
            <span className="user-meta">
              <span className="user-name">{user.name || user.email}</span>
              <span className="user-email">{user.email}</span>
            </span>
            <button className="icon-btn" onClick={onLogout} aria-label="Sign out" title="Sign out"><LogOut size={15} /></button>
          </div>
        </div>
      </nav>
    </>
  )
}
