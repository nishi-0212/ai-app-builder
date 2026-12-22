import { useState } from 'react'
import { api, setToken } from '../api.js'
import { ErrorNote } from '../components/ui.jsx'
import { Icon, Mark } from '../components/icons.jsx'

// Shown only when demo mode (automatic sign-in) is switched off.
export default function Login({ onLogin }) {
  const [mode, setMode] = useState('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [show, setShow] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const register = mode === 'register'
  const mismatch = register && confirm.length > 0 && confirm !== password

  const submit = async (e) => {
    e.preventDefault()
    if (register && confirm !== password) { setError(new Error('The two passwords are not the same. Type the same password in both boxes.')); return }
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
        <PasswordInput id="password" show={show} onToggle={() => setShow(!show)} autoComplete={register ? 'new-password' : 'current-password'}
          value={password} onChange={(e) => setPassword(e.target.value)} minLength={register ? 10 : 1} />
        {register && <p className="muted small">At least 10 characters, mixing letters with numbers or symbols.</p>}
        {register && (
          <>
            <label htmlFor="confirm">Confirm password</label>
            <PasswordInput id="confirm" show={show} onToggle={() => setShow(!show)} autoComplete="new-password" value={confirm}
              onChange={(e) => setConfirm(e.target.value)} minLength={10} invalid={mismatch} describedBy="confirm-note" />
            <p id="confirm-note" className={`small ${mismatch ? 'field-bad' : confirm && !mismatch ? 'field-ok' : 'muted'}`} aria-live="polite">
              {mismatch ? 'The passwords are not the same yet.' : confirm ? 'The passwords match.' : 'Type the same password again.'}</p>
          </>
        )}
        <ErrorNote error={error} />
        <button className="accent big full" disabled={busy || mismatch}>{busy ? 'One moment…' : register ? 'Create account' : 'Sign in'}</button>
        <p className="muted center-text">
          {register ? 'Already have an account? ' : 'New here? '}
          <button type="button" className="link" onClick={() => { setMode(register ? 'login' : 'register'); setError(null); setConfirm('') }}>
            {register ? 'Sign in' : 'Create an account'}</button>
        </p>
      </form>
    </div>
  )
}

// A password box with a button to show or hide what was typed.
function PasswordInput({ id, show, onToggle, invalid = false, describedBy, ...props }) {
  return (
    <div className="password-field">
      <input id={id} type={show ? 'text' : 'password'} required spellCheck={false} autoCapitalize="none"
        aria-invalid={invalid || undefined} aria-describedby={describedBy} {...props} />
      <button type="button" className="password-toggle" onClick={onToggle} aria-pressed={show}
        aria-label={show ? 'Hide password' : 'Show password'} title={show ? 'Hide password' : 'Show password'}>
        <Icon name={show ? 'eyeOff' : 'eye'} size={17} />
      </button>
    </div>
  )
}
