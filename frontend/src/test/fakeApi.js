import { vi } from 'vitest'

// A fake backend: routes are "METHOD /path" (query string ignored) -> body object, or a function(body, url) -> body,
// or { status, body }. Every request is recorded in `calls` with its parsed JSON body.
export function fakeApi(routes) {
  const calls = []
  const fetchMock = vi.fn(async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase()
    const path = String(url).split('?')[0]
    const body = init.body ? JSON.parse(init.body) : undefined
    calls.push({ method, path, url: String(url), body })
    let route = routes[`${method} ${path}`]
    if (route === undefined) return new Response(JSON.stringify({ error: { message: `no fake for ${method} ${path}` } }), { status: 404 })
    if (typeof route === 'function') route = route(body, String(url))
    const isReply = typeof route?.status === 'number' // { status: 404, body } (a numeric status, not e.g. status: "failed")
    const status = isReply ? route.status : 200
    const payload = isReply ? route.body : route
    return new Response(status === 204 ? null : JSON.stringify(payload ?? {}), { status, headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('fetch', fetchMock)
  return calls
}
