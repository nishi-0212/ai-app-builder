import { createPortal } from 'react-dom'
import { Icon } from './icons.jsx'
import { Component, createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'

// ---- toasts: short confirmations after an action ("Renamed", "Change applied") -------------------
const ToastContext = createContext(() => {})
export const useToast = () => useContext(ToastContext)

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([])
  const push = useCallback((text, kind = 'ok') => {
    const id = Math.random().toString(36).slice(2)
    setToasts((t) => [...t.slice(-3), { id, text, kind }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4500)
  }, [])
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            <span className="toast-icon"><Icon name={t.kind === 'ok' ? 'check' : 'x'} size={12} strokeWidth={3} /></span>{t.text}<span className="toast-timer" aria-hidden="true" />
          </div>))}
      </div>
    </ToastContext.Provider>
  )
}

// ---- modal dialog ---------------------------------------------------------------------------------
export function Modal({ title, children, onClose }) {
  const box = useRef(null)
  useEffect(() => {
    const key = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', key)
    box.current?.querySelector('input, button')?.focus()
    return () => window.removeEventListener('keydown', key)
  }, [onClose])
  // Rendered at the end of <body> so no page layout or animation can clip it.
  return createPortal(
    <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal pop" role="dialog" aria-modal="true" aria-label={title} ref={box}>
        <div className="row between"><h2>{title}</h2><button className="ghost icon-btn" aria-label="Close" onClick={onClose}><Icon name="x" /></button></div>
        {children}
      </div>
    </div>,
    document.body,
  )
}

// ---- error boundary: a broken screen shows a way out instead of a blank page ----------------------
export class ErrorBoundary extends Component {
  constructor(props) { super(props); this.state = { error: null } }
  static getDerivedStateFromError(error) { return { error } }
  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="card narrow center-text">
        <h2>Something went wrong on this screen</h2>
        <p className="muted">{String(this.state.error.message || this.state.error)}</p>
        <div className="row center">
          <button onClick={() => this.setState({ error: null })}>Try again</button>
          <a className="button primary" href="/app">Go to your projects</a>
        </div>
      </div>
    )
  }
}
