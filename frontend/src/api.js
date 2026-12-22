// Thin client for the backend REST API (same origin via the Vite proxy).
// The access token is kept in sessionStorage (cleared when the tab closes); no AI keys ever reach the browser.

const TOKEN_KEY = 'aiab_token'

export const getToken = () => sessionStorage.getItem(TOKEN_KEY)
export function setToken(token) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token)
  else { sessionStorage.removeItem(TOKEN_KEY); sessionStorage.removeItem('aiab_demo') }
}

// Local demo mode: the backend hands out a session for its built-in demo user (only when DEMO_AUTO_LOGIN
// is on, and only to this computer). Returns the user, or null when demo mode is off.
export async function ensureSession() {
  if (getToken()) {
    try { return await api('/api/users/me') } catch { setToken(null) }
  }
  const res = await fetch('/api/users/demo-session', { method: 'POST' })
  if (!res.ok) return null
  const body = await res.json()
  setToken(body.access_token)
  sessionStorage.setItem('aiab_demo', '1')
  return body.user
}

export class ApiError extends Error {
  constructor(status, body) {
    const detail = body?.error?.message || body?.detail
    super(typeof detail === 'string' ? detail : `Request failed (HTTP ${status})`)
    this.status = status
    this.body = body
    this.details = body?.error?.details
  }
}

export async function api(path, { method = 'GET', body, text = false, signal } = {}) {
  const headers = {}
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal })
  if (res.status === 401 && token) {
    setToken(null)
    window.dispatchEvent(new Event('aiab-logout'))
  }
  if (!res.ok) {
    let payload = null
    try { payload = await res.json() } catch { /* not JSON */ }
    throw new ApiError(res.status, payload)
  }
  if (res.status === 204) return null
  return text ? res.text() : res.json()
}

// Server-Sent Events over fetch (EventSource cannot send the Authorization header).
// Calls onEvent(type, data) for each event; resolves after the final "end" event.
export async function streamJob(jobId, onEvent, signal) {
  const res = await fetch(`/api/jobs/${jobId}/events`, { headers: { Authorization: `Bearer ${getToken()}` }, signal })
  if (!res.ok) throw new ApiError(res.status, null)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) return
    buffer += decoder.decode(value, { stream: true })
    let cut
    while ((cut = buffer.indexOf('\n\n')) >= 0) {
      const chunk = buffer.slice(0, cut)
      buffer = buffer.slice(cut + 2)
      let type = 'message'
      let data = ''
      for (const line of chunk.split('\n')) {
        if (line.startsWith('event:')) type = line.slice(6).trim()
        else if (line.startsWith('data:')) data += line.slice(5).trim()
      }
      if (data) onEvent(type, JSON.parse(data))
      if (type === 'end' || type === 'timeout') return
    }
  }
}

export const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString() : '')
export const fmtMs = (ms) => (ms == null ? '' : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`)

// Downloads a file from an authenticated endpoint (a plain link can't send the Authorization header).
export async function download(path, fallbackName) {
  const res = await fetch(path, { headers: { Authorization: `Bearer ${getToken()}` } })
  if (!res.ok) {
    let payload = null
    try { payload = await res.json() } catch { /* not JSON */ }
    throw new ApiError(res.status, payload)
  }
  const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '')?.[1] || fallbackName
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10000)
}

export const isDemoSession = () => sessionStorage.getItem('aiab_demo') === '1'
