import { useState } from 'react'
import { api, setToken } from '../api.js'
import { ErrorNote } from '../components/ui.jsx'
import { Mark } from '../components/icons.jsx'

// Shown only when demo mode (automatic sign-in) is switched off.
export default function Login({ onLogin }) {
  const [mode, setMode] = useState('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const register = mode === 'register'

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      if (register) await api('/api/users/register', { method: 'POST', body: { email, password } })
      const out = await api('/api/users/login', { method: 'POST', body: { email, password } })
      setToken(out.access_token)
      onLogin(out.user)
    } catch (err) { setError(err) } finally { setBusy(false) }
  }
  return (
    <div className="auth">
      <div className="auth-side">
        <div className="auth-aurora" aria-hidden="true"><span /><span /><span /></div>
        <div className="brand big"><Mark size={28} /><span>AI App Builder</span></div>
        <h1 className="display">Describe an app.<br />Get working, tested code.</h1>
        <ul className="ticks light">
          <li>Build new apps from a plain-language description</li>
          <li>Improve existing GitHub projects with AI</li>
          <li>Every change is shown first, checked with tests and can be undone</li>
        </ul>
      </div>
      <form className="card auth-card pop" onSubmit={submit}>
        <h2>{register ? 'Create your account' : 'Welcome back'}</h2>
        <p className="muted">{register ? 'It only takes a moment.' : 'Sign in to continue to your projects.'}</p>
        <label htmlFor="email">Email</label>
        <input id="email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
        <label htmlFor="password">Password</label>
        <input id="password" type="password" autoComplete={register ? 'new-password' : 'current-password'} value={password}
          onChange={(e) => setPassword(e.target.value)} required minLength={register ? 10 : 1} />
        {register && <p className="muted small">At least 10 characters, mixing letters with numbers or symbols.</p>}
        <ErrorNote error={error} />
        <button className="accent big full" disabled={busy}>{busy ? 'One moment…' : register ? 'Create account' : 'Sign in'}</button>
        <p className="muted center-text">
          {register ? 'Already have an account? ' : 'New here? '}
          <button type="button" className="link" onClick={() => { setMode(register ? 'login' : 'register'); setError(null) }}>
            {register ? 'Sign in' : 'Create an account'}</button>
        </p>
      </form>
    </div>
  )
}
