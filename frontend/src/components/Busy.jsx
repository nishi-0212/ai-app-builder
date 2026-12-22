// "Running now": whatever is working on this project (building, a change, setting up, the app itself, tests),
// shown on every tab with how long it has run and a way to stop it.
import { useEffect, useState } from 'react'
import { api } from '../api.js'
import { clock } from './fx.jsx'
import { Icon } from './icons.jsx'

const LABELS = {
  generation: 'Building the app', modification: 'Preparing a change', github_connect: 'Opening the project',
  github_analysis: 'Reading the project',
}
const EXEC_LABELS = { install: 'Setting up the app’s libraries', run: 'Running the app', test: 'Running the tests', lint: 'Checking the code' }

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
          if (alive && s?.active) setKinds({ [s.active.job_id]: s.active.kind })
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
        const label = j.job_type === 'execution' ? (EXEC_LABELS[kinds[j.id]] || 'Running the app’s code') : (LABELS[j.job_type] || 'Working')
        const started = Date.parse(j.started_at || j.created_at)
        const seconds = Number.isFinite(started) ? Math.max(0, Math.floor((now - started) / 1000)) : 0
        return (
          <div key={j.id} className="busy-row">
            <span className="busy-dot" aria-hidden="true" />
            <span><strong>Running now:</strong> {label}{j.message ? ` · ${j.message}` : ''} <span className="muted">({clock(seconds)})</span></span>
            <button className="ghost small" disabled={stopping === j.id} onClick={() => stop(j)}><Icon name="x" size={13} />{stopping === j.id ? 'Stopping…' : 'Stop it'}</button>
          </div>
        )
      })}
    </div>
  )
}

// The last lines a starting app printed, so a slow start shows what it is doing.
export function LiveLog({ jobId, lines = 6 }) {
  const [log, setLog] = useState([])
  useEffect(() => {
    let alive = true
    let after = 0
    const load = async () => {
      try {
        const events = await api(`/api/jobs/${jobId}/logs?after=${after}`)
        if (!alive || !events.length) return
        after = events[events.length - 1].id
        setLog((cur) => [...cur, ...events.map((e) => e.message)].slice(-lines))
      } catch { /* try again */ }
    }
    load()
    const t = setInterval(load, 2000)
    return () => { alive = false; clearInterval(t) }
  }, [jobId, lines])
  if (!log.length) return null
  return <pre className="terminal small-log">{log.join('\n')}</pre>
}
