export type FileInfo = {
  id: string
  filename: string
  ext: string
  kind: 'upload' | 'generated'
  size: number
  version: number
  parent_id: string | null
  indexed_chunks: number
  created_at: string
  summary?: Record<string, unknown> | null
  validation?: Validation | null
  status?: 'queued' | 'processing' | 'ready' | 'failed'
  stage?: string | null
  progress?: number
  error?: string | null
  datasets?: { table: string; rows: number; columns: number; sheet: string | null }[]
}

export type Validation = {
  passed: boolean
  score: number
  checks: { name: string; passed: boolean; detail: string }[]
  warnings: string[]
}

export type Source = {
  id: string
  type: 'document' | 'web' | 'data' | 'summary'
  title?: string
  url?: string
  file_id?: string
  score?: number
  snippet?: string
  sql?: string
  columns?: string[]
  rows?: unknown[][]
  row_count?: number
  elapsed_ms?: number
}

export type Step = { agent: string; detail: string; status?: string; query?: string }

export type Message = {
  id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string
  meta: {
    attachments?: string[]
    attachment_files?: FileInfo[]
    artifact_files?: FileInfo[]
    sources?: Source[]
    trace?: Step[]
    intent?: string
    validation?: Validation | null
  }
}

export type UserInfo = { id: string; email: string; name: string }
export class AuthError extends Error {}

export type SessionInfo = { id: string; title: string; created_at: string; updated_at: string }
export type SessionDetail = SessionInfo & { messages: Message[]; files: FileInfo[] }
export type Health = {
  status: string
  llm: { configured: boolean; model: string; fast_model: string }
  embeddings: string
  vector_store: string
  web_search: string
  database: string
}

// The backend runs on a free plan that sleeps when idle and takes up to a minute to wake. While it wakes,
// the edge answers 502/503/504 (or the connection fails): wait and retry instead of showing an error.
const WAKE_DELAYS_MS = [3000, 5000, 8000, 10000, 12000, 15000]

async function fetchWaking(url: string, init?: RequestInit): Promise<Response> {
  for (let attempt = 0; ; attempt++) {
    let res: Response | null = null
    try {
      res = await fetch(url, init)
      if (![502, 503, 504].includes(res.status)) return res
    } catch (err) {
      if ((err as Error).name === 'AbortError' || attempt >= WAKE_DELAYS_MS.length) throw err
    }
    if (attempt >= WAKE_DELAYS_MS.length) return res as Response
    window.dispatchEvent(new CustomEvent('docgen:waking', { detail: { attempt: attempt + 1 } }))
    await new Promise((r) => setTimeout(r, WAKE_DELAYS_MS[attempt]))
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetchWaking(`/api${path}`, init)
  window.dispatchEvent(new Event('docgen:awake'))
  if (res.status === 401 && !path.startsWith('/auth/')) {
    window.dispatchEvent(new Event('docgen:unauthorized'))
    throw new AuthError('Please sign in.')
  }
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* not json */
    }
    throw new Error(detail)
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

const json = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export const api = {
  me: () => request<UserInfo>('/auth/me'),
  login: (email: string, password: string) => request<{ user: UserInfo }>('/auth/login', json({ email, password })),
  register: (email: string, password: string, name: string) =>
    request<{ user: UserInfo }>('/auth/register', json({ email, password, name })),
  logout: () => request<void>('/auth/logout', { method: 'POST' }),
  authConfig: () => request<{ google_client_id: string | null }>('/auth/config'),
  googleLogin: (credential: string) => request<{ user: UserInfo }>('/auth/google', json({ credential })),
  health: () => request<Health>('/health'),
  sessions: () => request<SessionInfo[]>('/sessions'),
  createSession: () => request<SessionInfo>('/sessions', json({})),
  session: (id: string) => request<SessionDetail>(`/sessions/${id}`),
  rename: (id: string, title: string) =>
    request<SessionInfo>(`/sessions/${id}`, { ...json({ title }), method: 'PATCH' }),
  deleteSession: (id: string) => request<void>(`/sessions/${id}`, { method: 'DELETE' }),
  upload: (id: string, files: File[]) => {
    const form = new FormData()
    files.forEach((f) => form.append('files', f))
    return request<{ files: FileInfo[]; errors: string[] }>(`/sessions/${id}/files`, { method: 'POST', body: form })
  },
  files: (sessionId: string) => request<FileInfo[]>(`/sessions/${sessionId}/files`),
  file: (id: string) => request<FileInfo & { analysis: Record<string, any> | null }>(`/files/${id}`),
  downloadUrl: (id: string) => `/api/files/${id}/download`,
}

export type StreamEvent =
  | { type: 'user_message'; message: Message }
  | ({ type: 'step'; node: string } & Step)
  | { type: 'message'; message: Message }
  | { type: 'done' }

/** POST a message and read the Server-Sent Events stream of agent steps. */
export async function sendMessage(
  sessionId: string,
  content: string,
  attachments: string[],
  onEvent: (e: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/sessions/${sessionId}/messages`, { ...json({ content, attachments }), signal })
  if (!res.ok || !res.body) {
    let detail = `${res.status}`
    try {
      detail = (await res.json()).detail
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let idx
    while ((idx = buffer.indexOf('\n\n')) >= 0) {
      const chunk = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      if (chunk.startsWith('data: ')) onEvent(JSON.parse(chunk.slice(6)))
    }
  }
}

export const formatBytes = (n: number) =>
  n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`

/**
 * Resumable chunked upload for files of any size: the file is sliced in the browser,
 * chunks go up 3 at a time, each chunk is retried with backoff, then the server
 * assembles the file and queues it for processing.
 */
export async function uploadLarge(
  sessionId: string,
  file: File,
  onProgress: (fraction: number) => void,
  signal?: AbortSignal,
): Promise<FileInfo> {
  const start = await request<{ upload_id: string; chunk_size: number; chunks: number }>(
    `/sessions/${sessionId}/uploads`,
    json({ filename: file.name, size: file.size }),
  )
  let done = 0
  let next = 0
  const sendChunk = async (index: number) => {
    const blob = file.slice(index * start.chunk_size, Math.min(file.size, (index + 1) * start.chunk_size))
    for (let attempt = 0; ; attempt++) {
      try {
        const res = await fetch(`/api/uploads/${start.upload_id}/chunks/${index}`, { method: 'PUT', body: blob, signal })
        if (res.ok) break
        if (res.status < 500 && res.status !== 429) throw new Error((await res.json()).detail || `HTTP ${res.status}`)
        throw new Error(`HTTP ${res.status}`)
      } catch (e) {
        if (signal?.aborted || attempt >= 4) throw e
        await new Promise((r) => setTimeout(r, 500 * 2 ** attempt))
      }
    }
    done += 1
    onProgress(done / start.chunks)
  }
  const worker = async () => {
    while (next < start.chunks) await sendChunk(next++)
  }
  await Promise.all(Array.from({ length: Math.min(3, start.chunks) }, worker))
  return request<FileInfo>(`/uploads/${start.upload_id}/complete`, { method: 'POST', signal })
}
