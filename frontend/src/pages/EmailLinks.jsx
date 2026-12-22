// The pages the emailed links open: confirm your email, and choose a new password.
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, setToken } from '../api.js'
import { ErrorNote, Spinner } from '../components/ui.jsx'
import { Mark } from '../components/icons.jsx'
import { PasswordInput } from './Login.jsx'

// Read the token once and take it out of the address bar, so it isn't kept in history or shared by accident.
function useLinkToken() {
  const ref = useRef(undefined)
  if (ref.current === undefined) {
    ref.current = new URLSearchParams(window.location.search).get('token') || ''
    window.history.replaceState(null, '', window.location.pathname)
  }
  return ref.current
}

function Frame({ children }) {
  return (
    <div className="center">
      <div className="card auth-card pop" style={{ maxWidth: 440, width: '100%' }}>
        <div className="brand" style={{ marginBottom: 12 }}><Mark size={24} /><span>AI App Builder</span></div>
        {children}
      </div>
    </div>
  )
}

export function VerifyEmail() {
  const token = useLinkToken()
  const [error, setError] = useState(null)
  const started = useRef(false)
  useEffect(() => {
    if (started.current) return
    started.current = true
    if (!token) { setError(new Error('This link is missing its code. Open the link from the email again.')); return }
    api('/api/users/verify-email', { method: 'POST', body: { token } })
      .then((out) => { setToken(out.access_token); window.location.replace('/app') })
      .catch(setError)
  }, [token])
  return (
    <Frame>
      <h2>Confirming your email</h2>
      {error ? (
        <>
          <ErrorNote error={error} />
          <p className="muted">You can ask for a new link from the sign-in page.</p>
          <Link className="button primary" to="/app">Go to sign in</Link>
        </>
      ) : <Spinner label="One moment…" />}
    </Frame>
  )
}

export function ResetPassword() {
  const token = useLinkToken()
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [show, setShow] = useState(false)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const [error, setError] = useState(null)
  const mismatch = confirm.length > 0 && confirm !== password
  const submit = async (e) => {
    e.preventDefault()
    if (confirm !== password) { setError(new Error('The two passwords are not the same.')); return }
    setBusy(true); setError(null)
    try {
      await api('/api/users/reset-password', { method: 'POST', body: { token, new_password: password } })
      setDone(true)
    } catch (err) { setError(err) } finally { setBusy(false) }
  }
  if (done) {
    return (
      <Frame>
        <h2>Password changed</h2>
        <p className="muted">You can now sign in with your new password.</p>
        <Link className="button primary" to="/app">Sign in</Link>
      </Frame>
    )
  }
  return (
    <Frame>
      <form onSubmit={submit}>
        <h2>Choose a new password</h2>
        <label htmlFor="new-password">New password</label>
        <PasswordInput id="new-password" show={show} onToggle={() => setShow(!show)} autoComplete="new-password"
          value={password} onChange={(e) => setPassword(e.target.value)} minLength={10} />
        <p className="muted small">At least 10 characters, mixing letters with numbers or symbols.</p>
        <label htmlFor="confirm-password">Confirm new password</label>
        <PasswordInput id="confirm-password" show={show} onToggle={() => setShow(!show)} autoComplete="new-password"
          value={confirm} onChange={(e) => setConfirm(e.target.value)} minLength={10} invalid={mismatch} />
        <ErrorNote error={error} />
        <button className="accent big full" disabled={busy || mismatch || !token}>{busy ? 'One moment…' : 'Save new password'}</button>
      </form>
    </Frame>
  )
}
