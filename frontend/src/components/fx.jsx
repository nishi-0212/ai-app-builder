// Interactive extras: theme, command palette, animated numbers, result ring and project tiles.
// No external requests, no libraries.
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { Icon, StatusIcon, toneOf } from './icons.jsx'

const reducedMotion = () => typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

// ---- theme: dark first, light available ---------------------------------------------------------------
const THEME_KEY = 'aiab_theme'
export function initialTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY)
    if (saved === 'light' || saved === 'dark') return saved
  } catch { /* storage blocked */ }
  return 'dark'
}
export function applyTheme(theme) { document.documentElement.dataset.theme = theme }

export function useTheme() {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme || initialTheme())
  useEffect(() => {
    applyTheme(theme)
    try { localStorage.setItem(THEME_KEY, theme) } catch { /* ignore */ }
  }, [theme])
  useEffect(() => {
    const flip = () => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))
    window.addEventListener('aiab-toggle-theme', flip)
    return () => window.removeEventListener('aiab-toggle-theme', flip)
  }, [])
  return [theme, () => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))]
}

export function ThemeToggle() {
  const [theme, toggle] = useTheme()
  const dark = theme === 'dark'
  return (
    <button className="icon-btn ghost" onClick={toggle} aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'} title={dark ? 'Light mode' : 'Dark mode'}>
      <Icon name={dark ? 'sun' : 'moon'} />
    </button>
  )
}

// ---- project tile: a monogram on the two brand colours, shifted per project -----------------------------
function hash(text) { let h = 0; for (const c of String(text)) h = (h * 31 + c.charCodeAt(0)) >>> 0; return h }
export function projectLook(p) {
  const words = String(p?.name || '?').replace(/[^\p{L}\p{N} ]/gu, ' ').trim().split(/\s+/).filter(Boolean)
  const mono = ((words[0]?.[0] || '?') + (words[1]?.[0] || words[0]?.[1] || '')).toUpperCase()
  return { tone: hash(p?.name || p?.id) % 5, mono } // spruce, clay, brass, sage, graphite
}
export function Cover({ project, size = 'md' }) {
  const { tone, mono } = projectLook(project)
  return <span className={`tile tile-${size} t${tone}`} aria-hidden="true">{mono}</span>
}

// ---- numbers that count up ----------------------------------------------------------------------------------
export function CountUp({ value, duration = 700 }) {
  const [shown, setShown] = useState(reducedMotion() ? value : 0)
  const from = useRef(0)
  useEffect(() => {
    if (reducedMotion()) { setShown(value); return undefined }
    const start = performance.now(); const a = from.current; let frame
    const step = (now) => {
      const t = Math.min(1, (now - start) / duration)
      setShown(Math.round(a + (value - a) * (1 - (1 - t) ** 3)))
      if (t < 1) frame = requestAnimationFrame(step); else from.current = value
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [value, duration])
  return <>{shown}</>
}

// ---- result ring ------------------------------------------------------------------------------------------------
export function Donut({ passed, total, ok }) {
  const pct = total ? passed / total : ok ? 1 : 0
  const r = 26; const c = 2 * Math.PI * r
  const [drawn, setDrawn] = useState(reducedMotion() ? pct : 0)
  useEffect(() => { const t = setTimeout(() => setDrawn(pct), 60); return () => clearTimeout(t) }, [pct])
  return (
    <div className={`donut ${ok ? 'ok' : 'bad'}`} aria-hidden="true">
      <svg viewBox="0 0 64 64">
        <circle cx="32" cy="32" r={r} className="track" />
        <circle cx="32" cy="32" r={r} className="value" strokeDasharray={c} strokeDashoffset={c * (1 - drawn)} />
      </svg>
      <span className="donut-label">{total ? <><CountUp value={Math.round(pct * 100)} />%</> : ok ? '✓' : '✗'}</span>
    </div>
  )
}

// ---- seconds since something started ------------------------------------------------------------------------------
// Seconds since `since` (a server time, so leaving the page and coming back keeps counting), or since `running`
// became true when no start time is known.
export function useElapsed(running, since = null) {
  const [s, setS] = useState(0)
  useEffect(() => {
    if (!running) return undefined
    const parsed = since ? Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(since) ? since : `${since}Z`) : NaN
    const start = Number.isFinite(parsed) ? Math.min(parsed, Date.now()) : Date.now()
    const tick = () => setS(Math.max(0, Math.floor((Date.now() - start) / 1000)))
    tick()
    const t = setInterval(tick, 1000)
    return () => clearInterval(t)
  }, [running, since])
  return s
}
export const clock = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`

// ---- command palette (Ctrl+K) ----------------------------------------------------------------------------------------
const ACTIONS = [
  { icon: 'blocks', label: 'Build a new app', hint: 'Describe it in plain words', to: '/build', keys: 'B' },
  { icon: 'branch', label: 'Improve a GitHub project', hint: 'Paste a link', to: '/import', keys: 'I' },
  { icon: 'projects', label: 'All projects', to: '/app', keys: 'P' },
  { icon: 'settings', label: 'AI settings', to: '/settings' },
  { icon: 'chart', label: 'Usage', to: '/settings/usage' },
  { icon: 'user', label: 'Account', to: '/settings/account' },
  { icon: 'moon', label: 'Switch light / dark mode', run: () => window.dispatchEvent(new Event('aiab-toggle-theme')) },
]
export function openPalette() { window.dispatchEvent(new Event('aiab-palette')) }

export function CommandPalette() {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const [projects, setProjects] = useState([])
  const navigate = useNavigate()
  const input = useRef(null)
  useEffect(() => {
    const key = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setOpen((o) => !o) }
    }
    const show = () => setOpen(true)
    window.addEventListener('keydown', key)
    window.addEventListener('aiab-palette', show)
    return () => { window.removeEventListener('keydown', key); window.removeEventListener('aiab-palette', show) }
  }, [])
  useEffect(() => {
    if (!open) return
    setQ(''); setSel(0)
    setTimeout(() => input.current?.focus(), 0)
    api('/api/projects').then(setProjects).catch(() => setProjects([]))
  }, [open])
  const term = q.trim().toLowerCase()
  const found = projects.filter((p) => !term || p.name.toLowerCase().includes(term)).slice(0, 6)
    .map((p) => ({ project: p, label: p.name, hint: p.project_type === 'github' ? 'Imported' : 'Built with AI', to: `/projects/${p.id}` }))
  const actions = ACTIONS.filter((a) => !term || a.label.toLowerCase().includes(term))
  const items = [...found, ...actions]
  const go = (item) => { setOpen(false); if (item.run) item.run(); else navigate(item.to) }
  const onKey = (e) => {
    if (e.key === 'Escape') setOpen(false)
    else if (e.key === 'ArrowDown') { e.preventDefault(); setSel((s) => Math.min(s + 1, items.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)) }
    else if (e.key === 'Enter' && items[sel]) go(items[sel])
  }
  if (!open) return null
  const row = (item, i) => (
    <li key={item.to + item.label} id={`pal-${i}`} role="option" aria-selected={i === sel}
      className={i === sel ? 'sel' : ''} onMouseMove={() => setSel(i)} onClick={() => go(item)}>
      {item.project ? <Cover project={item.project} size="xs" /> : <span className="palette-icon"><Icon name={item.icon} /></span>}
      <span className="palette-text">{item.label}</span>
      {item.project && <StatusIcon tone={toneOf(item.project.status)} />}
      {item.hint && <span className="palette-hint">{item.hint}</span>}
    </li>
  )
  return (
    <div className="overlay palette-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) setOpen(false) }}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Quick search">
        <div className="palette-input">
          <Icon name="search" />
          <input ref={input} value={q} onChange={(e) => { setQ(e.target.value); setSel(0) }} onKeyDown={onKey}
            placeholder="Type a command or search projects…" aria-label="Search projects or actions" role="combobox"
            aria-expanded="true" aria-controls="palette-list" aria-activedescendant={items[sel] ? `pal-${sel}` : undefined} />
        </div>
        <ul id="palette-list" role="listbox" className="palette-list">
          {items.length === 0 && <li className="palette-empty">No results for “{q}”</li>}
          {found.length > 0 && <li className="palette-group" role="presentation">Projects</li>}
          {found.map((item, i) => row(item, i))}
          {actions.length > 0 && <li className="palette-group" role="presentation">Actions</li>}
          {actions.map((item, i) => row(item, found.length + i))}
        </ul>
        <div className="palette-foot"><span><kbd>↑</kbd><kbd>↓</kbd> navigate</span><span><kbd>↵</kbd> open</span><span><kbd>esc</kbd> close</span></div>
      </div>
    </div>
  )
}
