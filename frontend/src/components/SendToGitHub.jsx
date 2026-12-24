import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import { ErrorNote, Note, Spinner, when } from './ui.jsx'
import { useToast } from './feedback.jsx'
import { Icon } from './icons.jsx'
import { ConnectButton } from './GitHubConnect.jsx'

const TOKEN_PAGE = 'https://github.com/settings/personal-access-tokens/new'

// "AI modification #3: Add a dark mode" -> "Add a dark mode"; "Revert AI modification #3" -> "Undo of change #3"
export const changeName = (subject) => subject
  .replace(/^AI modification #\d+:\s*/, '')
  .replace(/^Revert AI modification #(\d+).*/, 'Undo of change #$1')

// Applied changes live only in this copy of the repository. This sends them to GitHub as a pull request (a new
// branch the owner reviews), only after the person confirms, and then shows the live preview the hosting service
// (Render, Vercel, Netlify) builds for that pull request.
export function SendToGitHub({ projectId, refreshKey }) {
  const [info, setInfo] = useState(null)
  const [token, setToken] = useState('')
  const [remember, setRemember] = useState(false) // keeping the token on the server is opt-in
  const [asking, setAsking] = useState(false) // the "are you sure" step
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [sent, setSent] = useState(0) // bumps the preview after each send
  const toast = useToast()
  const load = () => api(`/api/github/${projectId}/send`).then(setInfo).catch(setError)
  useEffect(() => { load() }, [projectId, refreshKey])

  const send = async () => {
    setBusy(true); setError(null)
    try {
      const body = { confirm: true }
      if (needsToken) Object.assign(body, { token: token.trim(), save_token: remember })
      const out = await api(`/api/github/${projectId}/send`, { method: 'POST', body })
      toast(out.updated ? `Pull request #${out.number} updated` : `Sent: pull request #${out.number}`)
      setToken(''); setAsking(false); setSent((n) => n + 1)
      await load()
    } catch (e) {
      setError(e); setAsking(false)
      if (e.details?.reason === 'token_invalid') setInfo((i) => i && { ...i, token_saved: false })
    } finally { setBusy(false) }
  }
  const forget = async () => {
    try { await api(`/api/github/${projectId}/token`, { method: 'DELETE' }); toast('Token removed'); load() } catch (e) { setError(e) }
  }

  if (!info) return error ? <ErrorNote error={error} /> : null
  const linked = info.token_saved || info.account_connected
  // Connecting the GitHub account is the normal way; a pasted token only where this server can't connect accounts.
  const needsToken = !linked && !info.connect_available
  const ready = linked || (needsToken && token.trim().length >= 20)
  const changes = info.changes.map(changeName)
  const pr = info.pull_request
  return (
    <div className="card send-github">
      <h2><Icon name="branch" size={16} /> Send your changes to GitHub</h2>
      <p className="muted">Applied changes are only in this copy. Sending them opens a <strong>pull request</strong> on GitHub:
        a new branch that you (or the owner) can look at and merge. The main branch is not changed.</p>
      {info.reason === 'ssh' && <Note>This project was imported with an SSH link. Import it again with its https link to send changes.</Note>}
      {info.reason === 'nothing_to_send' && !pr && <p className="muted">Apply a change first; then you can send it from here.</p>}
      {changes.length > 0 && (
        <>
          <p>{pr ? 'Changes made since the import:' : `Will send ${changes.length === 1 ? 'this change' : `these ${changes.length} changes`}:`}</p>
          <ul className="ticks">{changes.map((c, i) => <li key={i}>{c}</li>)}</ul>
        </>
      )}
      {info.can_send && !linked && info.connect_available && (
        <div className="token-box">
          <p>Connect your GitHub account once, so changes can be sent from here.</p>
          <div><ConnectButton /></div>
        </div>
      )}
      {info.can_send && info.account_connected && !info.token_saved && (
        <p className="muted small"><Icon name="check" size={12} /> Connected to GitHub as <strong>{info.account_login}</strong>.</p>
      )}
      {info.can_send && needsToken && (
        <div className="token-box">
          <label htmlFor="gh-token">GitHub token that can write to this repository</label>
          <input id="gh-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder="github_pat_…" />
          <p className="muted small">Make one at <a href={TOKEN_PAGE} target="_blank" rel="noopener noreferrer">GitHub → Personal access tokens <Icon name="external" size={11} /></a>:
            choose only this repository, with <strong>Contents: Read and write</strong> and <strong>Pull requests: Read and write</strong>.</p>
          <label className="check"><input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
            Remember it for this project (kept encrypted on the server)</label>
        </div>
      )}
      {info.can_send && info.token_saved && (
        <p className="muted small"><Icon name="lock" size={12} /> A saved token is used. <button className="link" onClick={forget}>Remove it</button></p>
      )}
      {info.can_send && !asking && (
        <div className="row end">
          <button className="primary" disabled={busy || !ready} onClick={() => setAsking(true)}>
            <Icon name="branch" size={14} />Send to GitHub</button>
        </div>
      )}
      {asking && (
        <Note>
          <span>Send {changes.length === 1 ? 'this change' : `these ${changes.length} changes`} to GitHub as a pull request?</span>{' '}
          <button className="primary small" disabled={busy} onClick={send}>{busy ? 'Sending…' : 'Yes, send'}</button>{' '}
          <button className="ghost small" disabled={busy} onClick={() => setAsking(false)}>Cancel</button>
        </Note>
      )}
      <ErrorNote error={error} />
      {pr && <Preview key={`${pr.number}-${sent}`} projectId={projectId} />}
    </div>
  )
}

const CHECK_EVERY_MS = 20000
const STOP_AFTER_MS = 30 * 60 * 1000

// The live preview of the last pull request: checks every 20 s while it is being built.
export function Preview({ projectId }) {
  const [p, setP] = useState(null)
  const [error, setError] = useState(null)
  const started = useRef(Date.now())
  useEffect(() => {
    let alive = true
    let timer
    const check = async () => {
      try {
        const out = await api(`/api/github/${projectId}/preview`)
        if (!alive) return
        setP(out); setError(null)
        const open = out.pull_request?.state === 'open'
        if (open && ['waiting', 'building'].includes(out.state) && Date.now() - started.current < STOP_AFTER_MS) {
          timer = setTimeout(check, CHECK_EVERY_MS)
        }
      } catch (e) { if (alive) setError(e) }
    }
    check()
    return () => { alive = false; clearTimeout(timer) }
  }, [projectId])
  const again = async () => {
    try { setP(await api(`/api/github/${projectId}/preview`)) } catch (e) { setError(e) }
  }
  if (!p) return error ? <ErrorNote error={error} /> : <Spinner label="Looking for the preview…" />
  const pr = p.pull_request
  return (
    <div className="preview-box">
      {pr && (
        <p className="row between">
          <a href={pr.url} target="_blank" rel="noopener noreferrer"><Icon name="branch" size={13} /> Pull request #{pr.number} <Icon name="external" size={11} /></a>
          <span className="muted small">{pr.state === 'merged' ? 'Merged' : pr.state === 'closed' ? 'Closed' : 'Open'} · sent {when(pr.sent_at)}</span>
        </p>
      )}
      {p.state === 'ready' && p.preview_url && (
        <a className="button accent big" href={p.preview_url} target="_blank" rel="noopener noreferrer">
          <Icon name="eye" size={15} />See your change live <Icon name="external" size={12} /></a>
      )}
      {p.state === 'building' && <Spinner label="Building a preview of your change… This usually takes a few minutes." />}
      {p.message && <Note kind={p.state === 'failed' ? 'bad' : 'info'}>{p.message}</Note>}
      <ErrorNote error={error} />
      {p.state !== 'ready' && <div className="row end"><button className="ghost small" onClick={again}><Icon name="refresh" size={13} />Check again</button></div>}
    </div>
  )
}
