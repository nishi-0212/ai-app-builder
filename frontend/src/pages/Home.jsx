import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorNote, StatusChip, isBusy, when } from '../components/ui.jsx'
import { CountUp, Cover, openPalette } from '../components/fx.jsx'
import { Icon } from '../components/icons.jsx'
import { DotField, SlidingIndicator } from '../components/motion.jsx'
import { BuildBox } from './Build.jsx'
import { ImportBox } from './Import.jsx'

export default function Home() {
  const [projects, setProjects] = useState(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [error, setError] = useState(null)
  const segRef = useRef(null)
  useEffect(() => {
    const load = () => api('/api/projects').then(setProjects).catch(setError)
    load()
    const t = setInterval(load, 5000) // keeps "Working…" rows up to date
    return () => clearInterval(t)
  }, [])
  const q = query.trim().toLowerCase()
  const shown = (projects || [])
    .filter((p) => filter === 'all' || (filter === 'built' ? p.project_type === 'generated' : p.project_type === 'github'))
    .filter((p) => !q || `${p.name} ${p.description || ''} ${p.repository_url || ''}`.toLowerCase().includes(q))
    .sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1))
  const count = (f) => (projects || []).filter(f).length
  return (
    <>
      <section className="welcome">
        <DotField className="welcome-field" />
        <span className="eyebrow"><span className="eyebrow-dot" />Free AI first · you approve every change</span>
        <h1 className="display">What do you want to <em>build?</em></h1>
        <p className="lead">Describe it in plain words. The AI designs it, writes the code and tests, and checks that it works.</p>
        <div className="composer"><BuildBox big /></div>
        <div className="value-row" aria-label="How it works">
          <span><Icon name="chat" />Describe it</span><span className="sep" />
          <span><Icon name="bolt" />Built and tested for you</span><span className="sep" />
          <span><Icon name="shield" />Review every change, undo anything</span>
        </div>
      </section>

      <section className="panel import-panel">
        <div className="panel-icon"><Icon name="branch" size={18} /></div>
        <div className="min0 grow">
          <h2>Improve an existing project</h2>
          <p className="muted small">Paste a GitHub link. The AI reads the code and helps you change it safely. Nothing is sent to GitHub unless you approve a pull request.</p>
          <ImportBox />
        </div>
      </section>

      <section aria-labelledby="projects-title">
        <div className="list-toolbar">
          <div className="row">
            <h2 id="projects-title">Projects</h2>
            {projects?.length > 0 && (
              <span className="inline-stats">
                <span><b><CountUp value={projects.length} /></b> total</span>
                <span><b><CountUp value={count((p) => p.status === 'ready')} /></b> ready</span>
                <span><b><CountUp value={count((p) => p.project_type === 'github')} /></b> imported</span>
              </span>
            )}
          </div>
          {projects?.length > 0 && (
            <div className="row">
              <div className="seg" role="group" aria-label="Filter projects" ref={segRef}>
                <SlidingIndicator activeSelector="button.on" watch={filter} className="seg-slider" />
                {[['all', 'All'], ['built', 'Built'], ['imported', 'Imported']].map(([k, l]) => (
                  <button key={k} className={filter === k ? 'on' : ''} aria-pressed={filter === k} onClick={() => setFilter(k)}>{l}</button>))}
              </div>
              <div className="search-field">
                <Icon name="search" />
                <input type="search" className="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Filter…" aria-label="Search projects" />
              </div>
            </div>
          )}
        </div>
        <ErrorNote error={error} />
        {projects === null && !error && <div className="list">{[1, 2, 3].map((i) => <div key={i} className="list-row skeleton" />)}</div>}
        {projects?.length === 0 && (
          <div className="empty-state">
            <div className="empty-icon"><Icon name="blocks" size={20} /></div>
            <strong>No projects yet</strong>
            <p className="muted">Describe an app above, or paste a GitHub link, and it will appear here.</p>
          </div>
        )}
        {projects?.length > 0 && shown.length === 0 && (
          <p className="muted small">No projects match your search. <button className="link" onClick={openPalette}>Try quick search</button></p>
        )}
        {shown.length > 0 && (
          <div className="list">
            {shown.map((p, i) => (
              <Link key={p.id} to={`/projects/${p.id}`} className="list-row" style={{ '--i': Math.min(i, 12) }}>
                <Cover project={p} size="sm" />
                <div className="list-main min0">
                  <h3>{p.name}</h3>
                  <p className="truncate muted">{p.description || (p.project_type === 'github' ? p.repository_url : '') || (isBusy(p.status) ? 'Being prepared…' : '')}</p>
                </div>
                <span className="kind">{p.project_type === 'github' ? 'Imported' : 'Built with AI'}</span>
                <StatusChip status={p.status} />
                <span className="list-date">{when(p.updated_at || p.created_at)}</span>
                <Icon name="chevron" className="list-go" />
              </Link>
            ))}
          </div>
        )}
      </section>
    </>
  )
}
