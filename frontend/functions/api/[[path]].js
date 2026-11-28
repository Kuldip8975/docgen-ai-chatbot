// Cloudflare Pages Function: forwards every /api/* request to the FastAPI backend.
// The browser only ever talks to the Pages domain, so the HttpOnly login cookie stays
// first-party (SameSite=Lax), no CORS is needed, and the backend URL is never exposed.
//
// Pages project settings → Environment variables:
//   BACKEND_URL   https://your-backend.example.com   (no trailing slash)
//   PROXY_SECRET  the same random value as PROXY_SECRET in the backend's environment
// Streaming chat replies (Server-Sent Events) and file downloads pass through unbuffered.

const HOP_BY_HOP = ['connection', 'keep-alive', 'transfer-encoding', 'upgrade', 'host', 'cf-connecting-ip',
  'x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host', 'x-real-ip', 'x-proxy-secret', 'x-visitor-ip']

export async function onRequest({ request, env }) {
  if (!env.BACKEND_URL) {
    return new Response(JSON.stringify({ detail: 'BACKEND_URL is not configured for this deployment.' }),
      { status: 502, headers: { 'content-type': 'application/json' } })
  }
  const url = new URL(request.url)
  const target = new URL(url.pathname + url.search, env.BACKEND_URL)

  const headers = new Headers(request.headers)
  for (const h of HOP_BY_HOP) headers.delete(h)
  // the real visitor IP, for the backend's sign-in rate limit (trusted only with the shared secret)
  const visitor = request.headers.get('cf-connecting-ip') || ''
  headers.set('x-forwarded-for', visitor)
  headers.set('x-visitor-ip', visitor)
  headers.set('x-forwarded-proto', 'https')
  if (env.PROXY_SECRET) headers.set('x-proxy-secret', env.PROXY_SECRET)

  const init = { method: request.method, headers, redirect: 'manual' }
  if (!['GET', 'HEAD'].includes(request.method)) init.body = request.body

  try {
    const res = await fetch(target, init)
    return new Response(res.body, { status: res.status, statusText: res.statusText, headers: res.headers })
  } catch (err) {
    return new Response(JSON.stringify({ detail: 'The backend is not reachable right now. Please try again.' }),
      { status: 502, headers: { 'content-type': 'application/json' } })
  }
}
