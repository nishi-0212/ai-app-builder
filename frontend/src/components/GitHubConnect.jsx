import { useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorNote, Note, Spinner, when } from './ui.jsx'
import { useToast } from './feedback.jsx'
import { Icon } from './icons.jsx'

// "Connect GitHub": GitHub asks the person to allow this app, then sends them back to the page they were on.
export async function connectGitHub(returnTo = window.location.pathname) {
  const { url } = await api(`/api/github/oauth/start?return_to=${encodeURIComponent(returnTo)}`)
  window.location.assign(url)
}

export function ConnectButton({ label = 'Connect GitHub', className = 'primary' }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const go = async () => {
    setBusy(true); setError(null)
    try { await connectGitHub() } catch (e) { setError(e); setBusy(false) }
  }
  return (
    <>
      <button className={className} disabled={busy} onClick={go}><Icon name="branch" size={14} />{busy ? 'Opening GitHub…' : label}</button>
      <ErrorNote error={error} />
    </>
  )
}

// Back from GitHub (?github=connected or ?github=error&message=...): say so once, and tidy the address.
export function GitHubReturnNotice() {
  const location = useLocation()
  const navigate = useNavigate()
  const toast = useToast()
  const [problem, setProblem] = useState(null)
  useEffect(() => {
    const q = new URLSearchParams(location.search)
    const result = q.get('github')
    if (!result) return
    if (result === 'connected') toast('GitHub connected')
    else setProblem(q.get('message') || 'GitHub was not connected. Please try again.')
    q.delete('github'); q.delete('message')
    navigate({ pathname: location.pathname, search: q.toString() ? `?${q}` : '' }, { replace: true })
  }, [location.search])
  if (!problem) return null
  return <div className="github-return"><Note kind="bad">{problem} <button className="link" onClick={() => setProblem(null)}>Close</button></Note></div>
}

// Settings → GitHub: connect, see which account, disconnect.
export function GitHubAccount() {
  const [account, setAccount] = useState(null)
  const [error, setError] = useState(null)
  const toast = useToast()
  const load = () => api('/api/github/account').then(setAccount).catch(setError)
  useEffect(() => { load() }, [])
  if (!account) return error ? <ErrorNote error={error} /> : <Spinner label="Loading…" />
  const disconnect = async () => {
    try { await api('/api/github/account', { method: 'DELETE' }); toast('GitHub disconnected'); load() } catch (e) { setError(e) }
  }
  return (
    <div className="card">
      <h2><Icon name="branch" size={16} /> GitHub</h2>
      {account.connected ? (
        <>
          <p>Connected as <strong>{account.login}</strong>{account.connected_at ? ` since ${when(account.connected_at)}` : ''}.</p>
          <p className="muted">You can open your private projects and send the AI's changes to GitHub as pull requests.
            Nothing is sent unless you say so.</p>
          <button className="ghost" onClick={disconnect}>Disconnect GitHub</button>
        </>
      ) : account.available ? (
        <>
          <p>Connect your GitHub account to open your private projects and to send the AI's changes to GitHub.</p>
          <p className="muted small">GitHub will ask you to allow access to your repositories. Changes are only ever sent
            as a pull request, after you confirm, so your main code stays as it is until you merge.</p>
          <ConnectButton />
        </>
      ) : (
        <p className="muted">Connecting a GitHub account isn't set up on this server yet.</p>
      )}
      <ErrorNote error={error} />
    </div>
  )
}
