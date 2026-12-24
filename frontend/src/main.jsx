import { StrictMode, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, NavLink, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { api, ensureSession, isDemoSession, setToken } from './api.js'
import { stop as stopLocalBridge, syncWithSettings as syncLocalBridge } from './localBridge.js'
import Login from './pages/Login.jsx'
import { ResetPassword, VerifyEmail } from './pages/EmailLinks.jsx'
import Home from './pages/Home.jsx'
import Landing from './pages/Landing.jsx'
import Build from './pages/Build.jsx'
import Import from './pages/Import.jsx'
import Project from './pages/Project.jsx'
import Settings from './pages/Settings.jsx'
import { Spinner } from './components/ui.jsx'
import { ErrorBoundary, ToastProvider } from './components/feedback.jsx'
import { CommandPalette, Cover, ThemeToggle, applyTheme, initialTheme, openPalette } from './components/fx.jsx'
import { Icon, Mark, StatusIcon, toneOf } from './components/icons.jsx'
import { SidebarResizer, applySidebarWidth, initialSidebarWidth, useInteractiveSurface } from './components/motion.jsx'
import './styles.css'

function UserMenu({ user, onSignOut }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)
  useEffect(() => {
    const close = (e) => { if (!ref.current?.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [])
  const demo = isDemoSession()
  return (
    <div className="user-menu" ref={ref}>
      <button className="user-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="avatar">{demo ? 'D' : user.email[0].toUpperCase()}</span>
        <span className="user-name">{demo ? 'Demo mode' : user.email}</span>
      </button>
      {open && (
        <div className="menu pop" role="menu">
          <div className="menu-head">{demo ? <><strong>Demo mode</strong><span className="muted small">No sign-in needed on this computer</span></> : <><strong>Signed in</strong><span className="muted small">{user.email}</span></>}</div>
          <Link role="menuitem" to="/settings" onClick={() => setOpen(false)}><Icon name="settings" /> Settings</Link>
          <Link role="menuitem" to="/settings/usage" onClick={() => setOpen(false)}><Icon name="chart" /> Usage</Link>
          {!demo && <button role="menuitem" className="plain" onClick={onSignOut}><Icon name="logout" /> Sign out</button>}
        </div>
      )}
    </div>
  )
}


function Sidebar({ user, onSignOut, open, onClose }) {
  const location = useLocation()
  const [recent, setRecent] = useState([])
  useEffect(() => {
    let alive = true
    const load = () => api('/api/projects').then((list) => {
      if (alive) setRecent([...list].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1)).slice(0, 7))
    }).catch(() => {})
    load()
    const t = setInterval(load, 10000)
    return () => { alive = false; clearInterval(t) }
  }, [location.pathname])
  return (
    <aside className={`sidebar ${open ? 'open' : ''}`} aria-label="Sidebar">
      <div className="side-head">
        <Link to="/" className="brand" onClick={onClose} title="About AI App Builder"><Mark /><span>AI App Builder</span></Link>
        <button className="icon-btn ghost close-drawer" aria-label="Close menu" onClick={onClose}><Icon name="x" /></button>
      </div>
      <button className="side-search" onClick={() => { onClose(); openPalette() }}>
        <Icon name="search" /><span>Search</span><kbd>Ctrl K</kbd>
      </button>
      <nav aria-label="Main" className="side-nav" onClick={onClose}>
        <NavLink to="/app" end><Icon name="projects" />Projects</NavLink>
        <NavLink to="/build"><Icon name="blocks" />Build an app</NavLink>
        <NavLink to="/import"><Icon name="branch" />Improve a project</NavLink>
      </nav>
      {recent.length > 0 && (
        <div className="side-section">
          <div className="side-label">Recent</div>
          <nav aria-label="Recent projects" className="side-nav recent" onClick={onClose}>
            {recent.map((p) => (
              <NavLink key={p.id} to={`/projects/${p.id}`} title={p.name}>
                <Cover project={p} size="xs" /><span className="truncate">{p.name}</span>
                <StatusIcon tone={toneOf(p.status)} size={12} />
              </NavLink>
            ))}
          </nav>
        </div>
      )}
      <div className="side-foot">
        <nav aria-label="Settings" className="side-nav" onClick={onClose}>
          <NavLink to="/settings" end><Icon name="settings" />Settings</NavLink>
          <NavLink to="/settings/usage"><Icon name="chart" />Usage</NavLink>
        </nav>
        <div className="side-user"><UserMenu user={user} onSignOut={onSignOut} /><ThemeToggle /></div>
      </div>
      <SidebarResizer />
    </aside>
  )
}

function NotFound() {
  return (
    <div className="empty-page">
      <div className="big-404">404</div>
      <h1>Page not found</h1>
      <p className="muted">This page doesn't exist, or the project was deleted.</p>
      <Link className="button primary" to="/app">Go to your projects</Link>
    </div>
  )
}

function Shell() {
  const [user, setUser] = useState(undefined) // undefined = still checking, null = needs sign-in
  const [drawer, setDrawer] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  useInteractiveSurface()

  useEffect(() => {
    const start = () => ensureSession().then(setUser).catch(() => setUser(null))
    start()
    window.addEventListener('aiab-logout', start)
    return () => window.removeEventListener('aiab-logout', start)
  }, [])
  useEffect(() => { document.querySelector('.content')?.scrollTo(0, 0); window.scrollTo(0, 0) }, [location.pathname])
  useEffect(() => { if (user) syncLocalBridge() }, [user])

  if (user === undefined) return <div className="center"><div className="boot"><Mark size={40} /><Spinner label="Opening…" /></div></div>
  if (user === null) return <Login onLogin={setUser} />
  const signOut = () => { stopLocalBridge(); setToken(null); setUser(null); navigate('/app') }
  return (
    <div className="app">
      <a className="skip" href="#main">Skip to content</a>
      <Sidebar user={user} onSignOut={signOut} open={drawer} onClose={() => setDrawer(false)} />
      {drawer && <div className="scrim" onClick={() => setDrawer(false)} />}
      <div className="content">
        <div className="mobile-bar">
          <button className="icon-btn ghost" aria-label="Open menu" onClick={() => setDrawer(true)}><Icon name="menu" /></button>
          <Link to="/" className="brand"><Mark /><span>AI App Builder</span></Link>
          <button className="icon-btn ghost" aria-label="Quick search" onClick={openPalette}><Icon name="search" /></button>
        </div>
        <CommandPalette />
        <StorageWarning />
        <main id="main" key={location.pathname.split('/').slice(0, 3).join('/')} className="page">
          <ErrorBoundary key={location.pathname}>
            <Routes>
              <Route path="/app" element={<Home />} />
              <Route path="/build" element={<Build />} />
              <Route path="/import" element={<Import />} />
              <Route path="/projects/:id" element={<Project />} />
              <Route path="/projects/:id/:tab" element={<Project />} />
              <Route path="/settings" element={<Settings />} />
              <Route path="/settings/:section" element={<Settings />} />
              <Route path="*" element={<NotFound />} />
            </Routes>
          </ErrorBoundary>
        </main>
        <footer className="foot">Free AI for most steps · your code changes are shown before they are applied · nothing is pushed or published without your approval</footer>
      </div>
    </div>
  )
}

applyTheme(initialTheme())
applySidebarWidth(initialSidebarWidth())

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <BrowserRouter>
      <ToastProvider>
        <Routes>
          <Route path="/" element={<Landing />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route path="/*" element={<Shell />} />
        </Routes>
      </ToastProvider>
    </BrowserRouter>
  </StrictMode>,
)

// When the server keeps its data on a temporary disk (e.g. Render's free plan), say so: a restart deletes
// accounts and projects, so people should download what they want to keep.
function StorageWarning() {
  const [temporary, setTemporary] = useState(false)
  useEffect(() => { api('/api/users/auth-options').then((o) => setTemporary(o.storage_persistent === false)).catch(() => {}) }, [])
  if (!temporary) return null
  return (
    <div className="note bad storage-warning" role="note">
      <Icon name="shield" size={14} />
      <span><strong>Test server:</strong> accounts and projects are deleted when this server restarts. Download anything you want to keep.</span>
    </div>
  )
}
