// What is working on this project right now (building, a change, setting up, the app itself, checks), in plain
// words on every tab, with how long it has run and a way to stop it. No commands or log lines here.
import { useEffect, useState } from 'react'
import { api } from '../api.js'
import { clock } from './fx.jsx'
import { Icon } from './icons.jsx'

const LABELS = {
  generation: 'Building your app', modification: 'Preparing your change', github_connect: 'Opening the project',
  github_analysis: 'Reading the project',
}
const EXEC_LABELS = { install: 'Getting your app ready', build: 'Building your app', run: 'Your app is running', test: 'Running the checks', lint: 'Checking the code' }

export function BusyBanner({ projectId }) {
  const [jobs, setJobs] = useState([])
  const [kinds, setKinds] = useState({}) // execution job id -> install | run | test
  const [now, setNow] = useState(Date.now())
  const [stopping, setStopping] = useState(null)
  useEffect(() => {
    let alive = true
    const load = async () => {
      try {
        const list = (await api('/api/jobs?limit=30')).filter((j) => j.project_id === Number(projectId) && ['queued', 'running'].includes(j.status))
        if (!alive) return
        setJobs(list)
        if (list.some((j) => j.job_type === 'execution')) {
          const s = await api(`/api/projects/${projectId}/status`).catch(() => null)
          if (alive && s?.active) setKinds({ [s.active.job_id]: s.active.phase === 'building' ? 'build' : s.active.kind })
        }
      } catch { /* try again */ }
    }
    load()
    const t = setInterval(() => { load(); setNow(Date.now()) }, 4000)
    const tick = setInterval(() => setNow(Date.now()), 1000)
    return () => { alive = false; clearInterval(t); clearInterval(tick) }
  }, [projectId])
  if (!jobs.length) return null
  const stop = async (job) => {
    setStopping(job.id)
    try { await api(`/api/jobs/${job.id}/cancel`, { method: 'POST' }) } catch { /* already finished */ }
    setJobs((list) => list.filter((j) => j.id !== job.id))
    setStopping(null)
  }
  return (
    <div className="busy-banner" role="status">
      {jobs.map((j) => {
        const label = j.status === 'queued' ? 'Waiting for another job to finish'
          : j.job_type === 'execution' && /^Building/.test(j.message || '') ? 'Building your app'
            : j.job_type === 'execution' ? (EXEC_LABELS[kinds[j.id]] || 'Working on your app') : (LABELS[j.job_type] || 'Working')
        const started = Date.parse(j.started_at || j.created_at)
        const seconds = Number.isFinite(started) ? Math.max(0, Math.floor((now - started) / 1000)) : 0
        return (
          <div key={j.id} className="busy-row">
            <span className="busy-dot" aria-hidden="true" />
            <span><strong>{label}</strong> <span className="muted">· {clock(seconds)}</span></span>
            <button className="ghost small" disabled={stopping === j.id} onClick={() => stop(j)}><Icon name="x" size={13} />{stopping === j.id ? 'Stopping…' : 'Stop it'}</button>
          </div>
        )
      })}
    </div>
  )
}
