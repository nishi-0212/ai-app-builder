// "AI on your computer" when this app runs on a server on the internet: the server can't reach the user's
// computer, but this browser tab can. The tab collects the user's AI requests from the server, passes each one to
// the AI on this computer (Ollama, LM Studio, or another OpenAI-style server) and sends the answer back.
// Nothing here goes to an online AI service. Works while this app is open in a tab.
import { api } from './api.js'

const URL_KEY = 'aiab_local_ai_url'
const MODEL_KEY = 'aiab_local_ai_model'
export const DEFAULT_URL = 'http://localhost:11434'

let state = { running: false, status: 'off', models: [], model: '', url: '', error: '', handled: 0 }
const listeners = new Set()
const set = (patch) => { state = { ...state, ...patch }; listeners.forEach((fn) => fn(state)) }

export const bridgeState = () => state
export function subscribe(fn) { listeners.add(fn); fn(state); return () => listeners.delete(fn) }
export const savedUrl = () => localStorage.getItem(URL_KEY) || DEFAULT_URL
export const savedModel = () => localStorage.getItem(MODEL_KEY) || ''

const base = (url) => url.replace(/\/+$/, '').replace(/\/v1$/, '')

// Which models the AI on this computer offers (Ollama's own list, else the OpenAI-style list).
export async function findModels(url = savedUrl()) {
  const root = base(url)
  set({ status: 'looking', url: root, error: '' })
  try {
    let models = []
    try {
      const r = await fetch(`${root}/api/tags`)
      if (r.ok) models = ((await r.json()).models || []).map((m) => m.name || m.model).filter(Boolean)
    } catch { /* not Ollama: try the OpenAI-style list */ }
    if (!models.length) {
      const r = await fetch(`${root}/v1/models`)
      if (!r.ok) throw new Error(`it answered with HTTP ${r.status}`)
      models = ((await r.json()).data || []).map((m) => m.id).filter(Boolean)
    }
    models = models.filter((m) => !/embed/i.test(m))
    const chosen = models.includes(savedModel()) ? savedModel() : models[0] || ''
    set({ status: models.length ? 'ready' : 'no-models', models, model: chosen })
    return models
  } catch (e) {
    set({ status: 'unreachable', models: [], model: '', error: e.message || String(e) })
    return []
  }
}

export function choose({ url, model }) {
  if (url !== undefined) localStorage.setItem(URL_KEY, base(url))
  if (model !== undefined) { localStorage.setItem(MODEL_KEY, model); set({ model }) }
}

async function runOne(job) {
  const answer = {}
  try {
    if (!state.model) throw new Error('no model is chosen on this computer (Settings → AI assistant)')
    const body = { model: state.model, messages: job.messages, max_tokens: job.max_tokens, temperature: job.temperature, stream: false }
    if (job.json) body.response_format = { type: 'json_object' }
    const r = await fetch(`${state.url}/v1/chat/completions`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    const data = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error(data?.error?.message || data?.error || `HTTP ${r.status}`)
    const choice = data.choices?.[0] || {}
    Object.assign(answer, {
      text: choice.message?.content || '', finish_reason: choice.finish_reason || null, model: data.model || state.model,
      input_tokens: data.usage?.prompt_tokens ?? null, output_tokens: data.usage?.completion_tokens ?? null,
    })
  } catch (e) {
    answer.error = String(e.message || e).slice(0, 1900)
  }
  await api(`/api/ai/relay/${encodeURIComponent(job.id)}`, { method: 'POST', body: answer }).catch(() => {})
  set({ handled: state.handled + 1 })
}

let loop = null
// Start passing requests on (no-op if already running). Stops on its own when stop() is called.
export function start() {
  if (loop) return
  const token = {}
  loop = token
  set({ running: true })
  ;(async () => {
    if (state.status !== 'ready') await findModels()
    while (loop === token) {
      try {
        const job = await api('/api/ai/relay/next?wait=25')
        if (job) runOne(job) // in parallel, so this tab keeps answering the server while the AI works
      } catch (e) {
        if (e.status === 404 || e.status === 401) { stop(); return } // not used here, or signed out
        await new Promise((r) => setTimeout(r, 5000))
      }
    }
  })()
}

export function stop() { loop = null; set({ running: false }) }

// Start or stop to match the user's choice: on when this server uses the browser link and the user chose
// "AI on your computer".
export async function syncWithSettings() {
  try {
    const [providers, selection] = await Promise.all([api('/api/ai/providers'), api('/api/ai/selection')])
    const used = providers.some((p) => p.name === 'browser' && p.enabled)
    if (used && !selection.allow_external_providers) start()
    else stop()
    return used
  } catch { return false }
}
