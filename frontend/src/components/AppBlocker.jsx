import { api } from '../api.js'
import { Note } from './ui.jsx'

// Only one of your web apps can run at a time on this server. The server says so straight away when you press
// Start (also before a setup, when the app is to start after it). The Overview and "Test it" use this same check.

// The other app that holds the slot ({ project_id, project_name, execution_id }), or null for any other error.
export const blockerFrom = (error, projectId) => {
  const d = error?.details
  return d?.reason === 'app_running' && d.project_id !== Number(projectId) ? d : null
}

// Stop the other app and wait until it has really stopped (at most about 45 seconds).
export async function stopOther(blocker) {
  await api(`/api/projects/${blocker.project_id}/executions/${blocker.execution_id}/stop`, { method: 'POST' }).catch(() => {})
  for (let i = 0; i < 60; i++) {
    const s = await api(`/api/projects/${blocker.project_id}/status`).catch(() => null)
    if (!s?.active) return
    await new Promise((r) => setTimeout(r, 750))
  }
}

export function AppBlocker({ blocker, onStopAndStart }) {
  if (!blocker) return null
  return (
    <Note kind="info">
      <span><strong>{blocker.project_name}</strong> is running. Stop it to start this one.</span>{' '}
      <button className="primary small" onClick={onStopAndStart}>Stop {blocker.project_name} and start this one</button>
    </Note>
  )
}
