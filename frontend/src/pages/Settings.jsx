import { useEffect, useState } from 'react'
import { NavLink, useParams } from 'react-router-dom'
import { api, isDemoSession } from '../api.js'
import { ErrorNote, Note, Spinner } from '../components/ui.jsx'
import { useToast } from '../components/feedback.jsx'
import { Icon } from '../components/icons.jsx'

const ABOUT = {
  gemini: 'Google’s AI. Strong at writing code; the free tier has a daily limit.',
  groq: 'Very fast answers from open models, on a free plan.',
  nvidia: 'NVIDIA’s model catalog (Nemotron, Qwen, Kimi and others; Llama 4 when it is offered). Free for development, with a limit on requests per minute.',
  together: 'Open models (Llama, DeepSeek and others). Its free models are used first; a paid model is used only if the app owner allowed it by name, and it is marked “paid”.',
  openrouter: 'Access to several free models through one service.',
  ollama: 'Ollama on your computer. Install it from ollama.com, then download a model, e.g. “ollama pull llama3.1”.',
  localai: 'LM Studio, llama.cpp, Jan or another AI app on your computer that offers an OpenAI-style server.',
}
const isLlama4 = (id) => /llama-?4/i.test(id || '')

export default function Settings() {
  const { section = 'ai' } = useParams()
  return (
    <div className="settings">
      <h1>Settings</h1>
      <div className="tabs">
        <NavLink to="/settings" end className={section === 'ai' ? 'active' : ''}>AI assistant</NavLink>
        <NavLink to="/settings/usage" className={section === 'usage' ? 'active' : ''}>Usage</NavLink>
        <NavLink to="/settings/account" className={section === 'account' ? 'active' : ''}>Account</NavLink>
      </div>
      {section === 'usage' ? <Usage /> : section === 'account' ? <Account /> : <AISettings />}
    </div>
  )
}

function statusOf(p, freeCount) {
  if (!p.enabled) return ['Switched off here', '']
  if (!p.configured) return ['Not set up', '']
  if (p.available && freeCount === 0) return [p.is_local ? 'No models downloaded' : 'No free models right now', 'warn']
  if (p.available) return ['Connected', 'ok']
  if (p.budget_exhausted || p.cooldown_seconds > 0) return ['Resting (daily limit reached)', 'warn']
  return [p.is_local ? 'Not running' : 'Not reachable right now', 'bad']
}

function AISettings() {
  const [providers, setProviders] = useState(null)
  const [choice, setChoice] = useState(null) // { provider, model, allow_external_providers }
  const [models, setModels] = useState([])
  const [llama4, setLlama4] = useState(undefined) // [{provider, model}] once known
  const [freeCounts, setFreeCounts] = useState({}) // provider -> number of usable free models
  const [local, setLocal] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const toast = useToast()

  const load = (refresh = false) => api(`/api/ai/status${refresh ? '?refresh=true' : ''}`).then((s) => setProviders(s.providers)).catch(setError)
  const findLlama4 = (refresh = false) => api(`/api/ai/models${refresh ? '?refresh=true' : ''}`)
    .then((r) => {
      setFreeCounts(Object.fromEntries(r.providers.filter((p) => !p.error).map((p) => [p.provider, (p.models || []).length])))
      setLlama4(r.providers.flatMap((p) => (p.models || []).filter((m) => isLlama4(m.id)).map((m) => ({ provider: p.provider, model: m.id }))))
    })
    .catch(() => setLlama4([]))
  useEffect(() => {
    load()
    findLlama4()
    api('/api/ai/local').then(setLocal).catch(() => setLocal(null))
    api('/api/ai/selection').then((s) => setChoice({ provider: s.provider, model: s.model, allow_external_providers: s.allow_external_providers })).catch(setError)
  }, [])
  useEffect(() => {
    if (!choice?.provider) { setModels([]); return }
    api(`/api/ai/models?provider=${encodeURIComponent(choice.provider)}`)
      .then((r) => {
        const list = r.providers?.[0]?.models || []
        setModels(list)
        if (!choice.model && list.length) setChoice((c) => ({ ...c, model: r.providers[0].default_model || list[0].id }))
      }).catch(() => setModels([]))
  }, [choice?.provider])

  if (!providers || !choice) return error ? <ErrorNote error={error} /> : <Spinner label="Checking the AI services…" />
  const onDevice = !choice.allow_external_providers
  const cloud = providers.filter((p) => !p.is_local && p.enabled)
  const locals = providers.filter((p) => p.is_local)
  const localPossible = locals.some((p) => p.enabled)
  const localRunning = locals.some((p) => p.available)
  const shown = onDevice ? locals.filter((p) => p.enabled) : cloud
  const setMode = (device) => setChoice({ allow_external_providers: !device, provider: null, model: null })
  const pick = (provider) => setChoice({ ...choice, provider, model: null })
  const name = (id) => providers.find((p) => p.name === id)?.display_name || id
  const save = async () => {
    setBusy(true); setError(null)
    try {
      await api('/api/ai/selection', { method: 'PUT', body: choice })
      toast('AI settings saved')
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (
    <>
      <div className="card">
        <div className="row between"><h2>Where should the AI run?</h2>
          <button className="ghost small" onClick={() => { load(true); findLlama4(true) }}><Icon name="refresh" size={14} />Check again</button></div>
        <div className="modes" role="radiogroup" aria-label="Where the AI runs">
          <button role="radio" aria-checked={!onDevice} className={`mode ${!onDevice ? 'on' : ''}`} onClick={() => setMode(false)}>
            <span className="mode-icon"><Icon name="cloud" size={22} /></span>
            <strong>Online AI</strong>
            <span className="muted small">Our connected cloud services. Fast, nothing to install. Your descriptions and code are sent to the service that answers.</span>
          </button>
          <button role="radio" aria-checked={onDevice} className={`mode ${onDevice ? 'on' : ''}`} onClick={() => setMode(true)} disabled={!localPossible}>
            <span className="mode-icon"><Icon name="cpu" size={22} /></span>
            <strong>AI on your computer</strong>
            <span className="muted small">{localPossible
              ? 'Your own AI, such as Ollama or LM Studio. Private: nothing leaves your computer. It must be installed and running.'
              : 'Not available here: this copy of the app runs on a server on the internet, so it can’t reach an AI on your computer.'}</span>
          </button>
        </div>

        <h3>{onDevice ? 'Which AI on your computer?' : 'Which online service?'}</h3>
        <p className="muted small">{onDevice ? 'Automatic uses whichever is running.' : 'Free services and free models are always tried first. A paid model is used only if the app owner allowed it by name, only after every free one has failed, and it is marked “paid”.'}</p>
        <div className="choices" role="radiogroup" aria-label="AI service">
          <button role="radio" aria-checked={!choice.provider} className={`choice ${!choice.provider ? 'on' : ''}`} onClick={() => pick(null)}>
            <strong>Automatic <span className="chip run">Recommended</span></strong>
            <span className="muted small">{onDevice ? 'Uses the AI on your computer that is running.' : 'Uses the best available free service and moves to the next one when one is busy or out of free requests.'}</span>
          </button>
          {shown.map((p) => {
            const [label, cls] = statusOf(p, freeCounts[p.name])
            return (
              <button key={p.name} role="radio" aria-checked={choice.provider === p.name} disabled={!p.configured || freeCounts[p.name] === 0}
                className={`choice ${choice.provider === p.name ? 'on' : ''}`} onClick={() => pick(p.name)}>
                <strong>{p.display_name} <span className={`chip ${cls}`}>{label}</span></strong>
                <span className="muted small">{ABOUT[p.name] || p.cost_note}</span>
              </button>
            )
          })}
        </div>
        {choice.provider && (
          <div className="field">
            <label htmlFor="model">Model</label>
            <select id="model" value={choice.model || ''} onChange={(e) => setChoice({ ...choice, model: e.target.value })}>
              {models.length === 0 && <option value="">{onDevice ? 'No models found: download one first' : 'Loading the free models…'}</option>}
              {models.map((m) => <option key={m.id} value={m.id}>{(m.display_name || m.id) + (isLlama4(m.id) ? ' · Llama 4' : '') + (m.is_free === false ? ' · paid' : '')}</option>)}
            </select>
          </div>
        )}
        {!onDevice && (
          <Note kind="info"><span>
            <strong>Llama 4</strong> is tried first on any service that offers it free.{' '}
            {llama4 === undefined ? 'Checking…' : llama4.length
              ? <>Right now: {llama4.map((l) => `${l.model} on ${name(l.provider)}`).join(', ')}.</>
              : <>Right now none of the connected services offers it free, so the other free models are used. You can run it on your computer with Ollama (“ollama pull llama4”; it needs a powerful computer).</>}
          </span></Note>
        )}
        {onDevice && !localRunning && <Note kind="bad">No AI is running on your computer yet, so AI features won't work in this mode until you start one (see below).</Note>}
        <ErrorNote error={error} />
        <div className="row end"><button className="primary" disabled={busy || (choice.provider && !choice.model)} onClick={save}>Save</button></div>
      </div>
      {onDevice && local?.editable && <LocalAI local={local} onSaved={(l) => { setLocal(l); load(true) }} />}
      <TryAI />
    </>
  )
}

// Where to find the AI on your computer, with how to start each kind.
function LocalAI({ local, onSaved }) {
  const [ollama, setOllama] = useState(local.ollama_url || '')
  const [other, setOther] = useState(local.localai_url || '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const toast = useToast()
  const save = async (e) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      onSaved(await api('/api/ai/local', { method: 'PUT', body: { ollama_url: ollama, localai_url: other } }))
      toast('Addresses saved; checking them now')
    } catch (err) { setError(err) } finally { setBusy(false) }
  }
  return (
    <form className="card" onSubmit={save}>
      <h2>Your AI's address</h2>
      <p className="muted">Usually you don't need to change these. They must point at this computer or your home network.</p>
      <div className="grid2">
        <div className="field">
          <label htmlFor="ollama-url">Ollama</label>
          <input id="ollama-url" type="url" value={ollama} onChange={(e) => setOllama(e.target.value)} placeholder="http://localhost:11434" />
          <span className="muted small">Install from ollama.com, then run “ollama pull llama3.1” (or “llama4” on a powerful computer).</span>
        </div>
        <div className="field">
          <label htmlFor="other-url">LM Studio, llama.cpp, Jan…</label>
          <input id="other-url" type="url" value={other} onChange={(e) => setOther(e.target.value)} placeholder="http://localhost:1234/v1" />
          <span className="muted small">LM Studio: start the server (Developer tab), address http://localhost:1234/v1. llama.cpp: “llama-server -m model.gguf”, address http://localhost:8080/v1.</span>
        </div>
      </div>
      <ErrorNote error={error} />
      <div className="row end"><button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save and check'}</button></div>
    </form>
  )
}

function TryAI() {
  const [prompt, setPrompt] = useState('In one sentence, what can you help me build?')
  const [answer, setAnswer] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const send = async (e) => {
    e.preventDefault()
    setBusy(true); setError(null); setAnswer(null)
    try { setAnswer(await api('/api/ai/test', { method: 'POST', body: { prompt, max_output_tokens: 300 } })) } catch (err) { setError(err) } finally { setBusy(false) }
  }
  return (
    <form className="card" onSubmit={send}>
      <h2>Say hello to the AI</h2>
      <p className="muted">A quick way to check that the AI answers with your current settings.</p>
      <div className="row nowrap">
        <input type="text" value={prompt} onChange={(e) => setPrompt(e.target.value)} maxLength={500} required aria-label="Message to the AI" />
        <button className="primary" disabled={busy}>{busy ? 'Asking…' : 'Send'}</button>
      </div>
      {answer && (
        <div className="answer">
          <p>{answer.text}</p>
          <span className="muted small">Answered by {answer.provider} in {(answer.latency_ms / 1000).toFixed(1)} s</span>
        </div>
      )}
      <ErrorNote error={error} />
    </form>
  )
}

const LIMIT_LABELS = {
  projects: ['Projects', 'in total'], generations_today: ['Apps built', 'today'],
  modifications_today: ['Changes requested', 'today'],
}

function Usage() {
  const [usage, setUsage] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => { api('/api/users/usage').then(setUsage).catch(setError) }, [])
  if (!usage) return error ? <ErrorNote error={error} /> : <Spinner label="Loading…" />
  const providers = usage.by_provider.filter((p) => p.requests > 0)
  const max = Math.max(1, ...providers.map((p) => p.requests))
  return (
    <>
      <div className="stats">
        {Object.entries(usage.limits).map(([key, l]) => {
          const [label, when] = LIMIT_LABELS[key] || [key.replace(/_/g, ' '), '']
          const pct = l.limit ? Math.min(100, (l.used / l.limit) * 100) : 0
          return (
            <div key={key} className="card stat">
              <span className="muted small">{label} {when}</span>
              <strong>{l.used} <span className="muted">of {l.limit}</span></strong>
              <div className={`bar thin ${pct >= 100 ? 'full' : ''}`}><div style={{ width: `${pct}%` }} /></div>
            </div>
          )
        })}
        <div className="card stat">
          <span className="muted small">AI requests today</span>
          <strong>{usage.requests_today}</strong>
          <span className="muted small">{usage.total_requests} in the last {usage.period_days} days</span>
        </div>
      </div>
      <div className="card">
        <h2>AI services used (last {usage.period_days} days)</h2>
        {providers.length === 0 ? <p className="muted">No AI requests yet.</p> : (
          <ul className="bars">
            {providers.map((p) => (
              <li key={p.provider}>
                <span className="bar-label">{p.provider}</span>
                <div className="hbar"><div style={{ width: `${(p.requests / max) * 100}%` }} /></div>
                <span className="muted small">{p.requests} requests{p.failed ? ` · ${p.failed} busy/failed` : ''}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="muted small">Limits keep usage within the free tiers. They reset every day.</p>
      </div>
    </>
  )
}

function Account() {
  const [me, setMe] = useState(null)
  const [form, setForm] = useState({ current: '', next: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const toast = useToast()
  useEffect(() => { api('/api/users/me').then(setMe).catch(setError) }, [])
  const demo = isDemoSession()
  const change = async (e) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      await api('/api/users/me/password', { method: 'POST', body: { current_password: form.current, new_password: form.next } })
      setForm({ current: '', next: '' }); toast('Password changed')
    } catch (err) { setError(err) } finally { setBusy(false) }
  }
  if (!me) return error ? <ErrorNote error={error} /> : <Spinner label="Loading…" />
  return (
    <>
      <div className="card">
        <h2>Your account</h2>
        <dl className="facts">
          <dt>Email</dt><dd>{demo ? 'Demo user' : me.email}</dd>
          <dt>Member since</dt><dd>{new Date(me.created_at).toLocaleDateString()}</dd>
        </dl>
      </div>
      {demo ? (
        <div className="card"><h2>Demo mode</h2>
          <p className="muted">This computer opens the app without signing in. To use personal accounts instead, set
            <code> DEMO_AUTO_LOGIN=false</code> in the backend settings file and restart.</p></div>
      ) : (
        <form className="card" onSubmit={change}>
          <h2>Change password</h2>
          <label htmlFor="cur">Current password</label>
          <input id="cur" type="password" autoComplete="current-password" value={form.current} onChange={(e) => setForm({ ...form, current: e.target.value })} required />
          <label htmlFor="new">New password</label>
          <input id="new" type="password" autoComplete="new-password" value={form.next} onChange={(e) => setForm({ ...form, next: e.target.value })} required minLength={10} />
          <ErrorNote error={error} />
          <div className="row end"><button className="primary" disabled={busy}>Change password</button></div>
        </form>
      )}
    </>
  )
}
