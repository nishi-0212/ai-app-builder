import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorNote } from '../components/ui.jsx'
import { ConnectButton } from '../components/GitHubConnect.jsx'

export function ImportBox() {
  const [url, setUrl] = useState('')
  const [more, setMore] = useState(false)
  const [branch, setBranch] = useState('')
  const [token, setToken] = useState('')
  const [saveToken, setSaveToken] = useState(false)
  const [cloudOK, setCloudOK] = useState(false)
  const [privateAI, setPrivateAI] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [account, setAccount] = useState(null) // the connected GitHub account opens private projects
  const navigate = useNavigate()
  useEffect(() => { if (more && !account) api('/api/github/account').then(setAccount).catch(() => {}) }, [more])
  const tokenField = account && !account.connected && !account.available // only where accounts can't be connected
  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      const body = { repository_url: url.trim(), local_only: privateAI, allow_external_ai: cloudOK && !privateAI }
      if (branch.trim()) body.branch = branch.trim()
      if (token.trim()) Object.assign(body, { token: token.trim(), save_token: saveToken })
      const out = await api('/api/github/connect', { method: 'POST', body })
      navigate(`/projects/${out.project.id}`, { state: { jobId: out.job_id, kind: 'import' } })
    } catch (err) { setError(err); setBusy(false) }
  }
  return (
    <form onSubmit={submit}>
      <label htmlFor="repo" className="sr-only">GitHub link</label>
      <div className="row nowrap">
        <input id="repo" type="url" value={url} onChange={(e) => setUrl(e.target.value)} required placeholder="https://github.com/owner/project" />
        <button className="primary" disabled={busy || !url.trim()}>{busy ? 'Opening…' : 'Open project'}</button>
      </div>
      <p className="muted small">Example: <button type="button" className="link" onClick={() => setUrl('https://github.com/expressjs/cors')}>github.com/expressjs/cors</button>.
        {' '}Your copy stays in this app. Nothing is sent to GitHub unless you approve a pull request.{' '}
        <button type="button" className="link" onClick={() => setMore(!more)} aria-expanded={more}>{more ? 'Fewer options' : 'Private project or another branch?'}</button></p>
      {more && (
        <div className="options">
          <div className="grid2">
            <div className="field"><label htmlFor="branch">Branch <span className="muted">(optional)</span></label>
              <input id="branch" type="text" value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="The main branch if empty" /></div>
            {tokenField && <div className="field"><label htmlFor="token">Access token for a private project</label>
              <input id="token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder="Read-only GitHub token" /></div>}
            {account?.connected && <p className="muted small">Your GitHub account <strong>{account.login}</strong> is connected, so your private projects open too.</p>}
            {account && !account.connected && account.available && (
              <div className="field"><span className="muted small">Private project? Connect your GitHub account first.</span>
                <div><ConnectButton className="ghost" /></div></div>
            )}
          </div>
          {token && <label className="check"><input type="checkbox" checked={saveToken} onChange={(e) => setSaveToken(e.target.checked)} />
            <span>Remember the token (stored encrypted)</span></label>}
          <label className="check"><input type="checkbox" checked={cloudOK} disabled={privateAI} onChange={(e) => setCloudOK(e.target.checked)} />
            <span>For a private project: allow online AI services to read a summary of it. Without this, private projects use on-device AI only.</span></label>
          <label className="check"><input type="checkbox" checked={privateAI} onChange={(e) => setPrivateAI(e.target.checked)} />
            <span>Keep this project private: on-device AI only, even if it's public</span></label>
        </div>
      )}
      <ErrorNote error={error} />
    </form>
  )
}

export default function Import() {
  return (
    <div className="narrow">
      <span className="eyebrow"><span className="eyebrow-dot" />GitHub</span>
      <h1>Improve an existing project</h1>
      <p className="lead">Paste a GitHub link. The AI reads the code and explains it, and then you can ask it for changes and check them with the project's own tests.</p>
      <div className="card"><ImportBox /></div>
    </div>
  )
}
