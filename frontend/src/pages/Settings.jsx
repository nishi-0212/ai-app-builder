import { useEffect, useState } from 'react'
import { NavLink, useParams } from 'react-router-dom'
import { api, isDemoSession } from '../api.js'
import { ErrorNote, Note, Spinner } from '../components/ui.jsx'
import { useToast } from '../components/feedback.jsx'
import { Icon } from '../components/icons.jsx'

const ABOUT = {
  gemini: 'Google’s AI. Strong at writing code; the free tier has a daily limit.',
  groq: 'Very fast answers from open models, on a free plan.',
  ollama: 'Runs on this computer. Private: nothing leaves your machine. Needs Ollama installed.',
  openrouter: 'Access to several free models through one service.',
}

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

function statusOf(p) {
  if (!p.configured) return ['Not set up', '']
  if (p.available) return ['Connected', 'ok']
  if (p.budget_exhausted || p.cooldown_seconds > 0) return ['Resting (daily limit reached)', 'warn']
  return [p.is_local ? 'Not running on this computer' : 'Not reachable right now', 'bad']
}

function AISettings() {
  const [providers, setProviders] = useState(null)
  const [choice, setChoice] = useState(null) // { provider, model, allow_external_providers }
  const [models, setModels] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const toast = useToast()

  const load = (refresh = false) => api(`/api/ai/status${refresh ? '?refresh=true' : ''}`).then((s) => setProviders(s.providers)).catch(setError)
  useEffect(() => {
    load()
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
  const enabled = providers.filter((p) => p.enabled)
  const local = enabled.find((p) => p.is_local)
  const pick = (provider) => setChoice({ ...choice, provider, model: null })
  const save = async () => {
    setBusy(true); setError(null)
    try {
      await api('/api/ai/selection', { method: 'PUT', body: choice })
      toast('AI settings saved')
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  const privateOnly = !choice.allow_external_providers
  return (
    <>
      <div className="card">
        <div className="row between"><h2>Which AI should do the work?</h2>
          <button className="ghost small" onClick={() => load(true)}><Icon name="refresh" size={14} />Check again</button></div>
        <p className="muted">Only free services are used. Nothing ever switches to a paid service.</p>
        <div className="choices" role="radiogroup" aria-label="AI service">
          <button role="radio" aria-checked={!choice.provider} className={`choice ${!choice.provider ? 'on' : ''}`} onClick={() => pick(null)}>
            <strong>Automatic <span className="chip run">Recommended</span></strong>
            <span className="muted small">Uses the best available free service and switches automatically when one is busy.</span>
          </button>
          {enabled.map((p) => {
            const [label, cls] = statusOf(p)
            const usable = p.configured
            return (
              <button key={p.name} role="radio" aria-checked={choice.provider === p.name} disabled={!usable || (privateOnly && !p.is_local)}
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
              {models.length === 0 && <option value="">Loading the free models…</option>}
              {models.map((m) => <option key={m.id} value={m.id}>{m.display_name || m.id}</option>)}
            </select>
          </div>
        )}
        <label className="check toggle">
          <input type="checkbox" checked={privateOnly}
            onChange={(e) => setChoice({ ...choice, allow_external_providers: !e.target.checked, provider: e.target.checked ? null : choice.provider, model: e.target.checked ? null : choice.model })} />
          <span><strong>Keep everything on this computer</strong><br /><span className="muted small">Only on-device AI is used; no code or text is sent to online services.</span></span>
        </label>
        {privateOnly && !local?.available && <Note kind="bad">On-device AI isn't running on this computer, so AI features won't work in this mode until Ollama is installed and started.</Note>}
        <ErrorNote error={error} />
        <div className="row end"><button className="primary" disabled={busy || (choice.provider && !choice.model)} onClick={save}>Save</button></div>
      </div>
      <TryAI />
    </>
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
