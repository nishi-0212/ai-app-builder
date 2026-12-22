import { describe, expect, it } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { ensureSession, getToken, isDemoSession } from '../api.js'
import { RichText, friendly } from '../components/ui.jsx'
import { ToastProvider } from '../components/feedback.jsx'
import Home from '../pages/Home.jsx'
import { BuildBox } from '../pages/Build.jsx'
import { DeleteDialog } from '../pages/Project.jsx'
import { TestResult } from '../components/Testing.jsx'
import { Review } from '../components/Changes.jsx'
import Settings from '../pages/Settings.jsx'
import Login from '../pages/Login.jsx'
import { fakeApi } from './fakeApi.js'

const wrap = (ui, path = '/') => render(
  <ToastProvider><MemoryRouter initialEntries={[path]}>
    <Routes><Route path="*" element={ui} /><Route path="/projects/:id" element={<p>project page</p>} /></Routes>
  </MemoryRouter></ToastProvider>,
)
const PROJECTS = [
  { id: 1, name: 'expressjs/cors', project_type: 'github', status: 'ready', description: null, repository_url: 'https://github.com/expressjs/cors', updated_at: '2026-12-21T10:00:00Z' },
  { id: 2, name: 'Expense Totals', project_type: 'generated', status: 'ready', description: 'Totals per category', updated_at: '2026-12-21T12:00:00Z' },
  { id: 3, name: 'Book API', project_type: 'generated', status: 'generating', description: null, updated_at: '2026-12-21T11:00:00Z' },
]

describe('session', () => {
  it('signs in automatically in demo mode', async () => {
    fakeApi({ 'POST /api/users/demo-session': { access_token: 'tok', user: { id: 1, email: 'demo@local.test' } } })
    expect((await ensureSession()).email).toBe('demo@local.test')
    expect(getToken()).toBe('tok')
    expect(isDemoSession()).toBe(true)
  })
  it('asks for a sign-in when demo mode is off', async () => {
    fakeApi({ 'POST /api/users/demo-session': { status: 404, body: {} } })
    expect(await ensureSession()).toBeNull()
    expect(getToken()).toBeNull()
  })
})

describe('plain-language errors', () => {
  it('translates technical messages', () => {
    expect(friendly('All AI providers failed: gemini 429')).toMatch(/busy right now/)
    expect(friendly('Install the dependencies first (POST /api/projects/1/install with approve=true)')).toMatch(/Run tests/)
    expect(friendly('Something else')).toBe('Something else')
  })
  it('shows `code` in AI text as code, never as HTML', () => {
    const { container } = render(<p><RichText text="Call `split(total)` then <b>x</b>" /></p>)
    expect(container.querySelector('code').textContent).toBe('split(total)')
    expect(container.querySelector('b')).toBeNull()
    expect(container.textContent).toBe('Call split(total) then <b>x</b>')
  })
})

describe('home', () => {
  it('lists projects newest first, with search and filters', async () => {
    fakeApi({ 'GET /api/projects': PROJECTS })
    wrap(<Home />)
    const cards = await screen.findAllByRole('link', { name: /Built with AI|Imported/ })
    expect(cards.map((c) => within(c).getByRole('heading').textContent)).toEqual(['Expense Totals', 'Book API', 'expressjs/cors'])
    expect(within(cards[1]).getByText('Working…')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Imported' }))
    expect(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual(['expressjs/cors'])
    await userEvent.click(screen.getByRole('button', { name: 'All' }))
    await userEvent.type(screen.getByRole('searchbox'), 'category')
    expect(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual(['Expense Totals'])
  })
  it('shows a friendly empty state', async () => {
    fakeApi({ 'GET /api/projects': [] })
    wrap(<Home />)
    expect(await screen.findByText('No projects yet')).toBeInTheDocument()
  })
})

describe('build', () => {
  it('starts a build with the chosen options and opens the project', async () => {
    const calls = fakeApi({ 'POST /api/projects/generate': { project: { id: 7 }, job_id: 'j1' } })
    wrap(<BuildBox big />)
    const go = screen.getByRole('button', { name: 'Build my app →' })
    expect(go).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'To-do list' }))
    await userEvent.click(screen.getByRole('button', { name: 'More options' }))
    await userEvent.type(screen.getByLabelText(/Project name/), 'Tasks')
    await userEvent.click(screen.getByLabelText(/Ask me questions first/))
    await userEvent.click(go)
    expect(await screen.findByText('project page')).toBeInTheDocument()
    expect(calls[0].body).toMatchObject({ name: 'Tasks', clarification_mode: 'ask', local_only: false })
    expect(calls[0].body.prompt).toMatch(/to-do list/)
  })
})

describe('delete', () => {
  it('needs the project name typed before deleting', async () => {
    const calls = fakeApi({ 'DELETE /api/projects/4': { status: 204 } })
    let done = false
    wrap(<DeleteDialog project={{ id: 4, name: 'My app', project_type: 'generated' }} onClose={() => {}} onDone={() => { done = true }} />)
    const button = screen.getByRole('button', { name: 'Delete project' })
    expect(button).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Type the project name/), 'My app')
    await userEvent.click(button)
    await waitFor(() => expect(done).toBe(true))
    expect(calls[0].url).toBe('/api/projects/4?confirm=My%20app')
  })
})

const execution = (over) => ({
  id: 9, kind: 'test', status: 'failed', duration_ms: 5600, created_at: '2026-12-21T12:00:00Z', finished_at: '2026-12-21T12:00:06Z',
  output: 'raw pytest output', error: null,
  details: { results: { summary: { total: 8, passed: 5, failed: 3, errors: 0, skipped: 0 },
    failures: [{ test: 'tests/test_x.py::test_read_expenses_valid', message: 'AssertionError: 130 != 65' }] },
  analysis: { files: [{ path: 'tests/test_x.py' }, { path: 'expenses/analyzer.py' }] } },
  ...over,
})

describe('test results', () => {
  it('explains a failure in plain words and offers an AI fix', async () => {
    fakeApi({ 'GET /api/projects/1/executions/9': execution() })
    wrap(<TestResult projectId={1} executionId={9} />)
    expect(await screen.findByRole('heading', { name: '3 of 8 checks failed' })).toBeInTheDocument()
    expect(screen.getByText('read expenses valid')).toBeInTheDocument()
    expect(screen.getByText(/seems to be in expenses\/analyzer.py\./)).toBeInTheDocument() // test files are not blamed
    expect(screen.getByRole('button', { name: /Fix it with AI/ })).toBeInTheDocument()
  })
  it('celebrates a pass', async () => {
    fakeApi({ 'GET /api/projects/1/executions/9': execution({ status: 'succeeded', details: { results: { summary: { total: 8, passed: 8, failed: 0, errors: 0, skipped: 0 } } } }) })
    wrap(<TestResult projectId={1} executionId={9} />)
    expect(await screen.findByRole('heading', { name: 'All 8 checks passed' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Fix it with AI/ })).toBeNull()
  })
})

describe('change review', () => {
  it('requires confirmation for risky changes and applies with a test run', async () => {
    const mod = { id: 5, prompt: 'Remove the old module', approval_status: 'pending', summary: 'Deletes legacy.py', options: {},
      requires: ['approve_deletions'], files: [{ path: 'legacy.py', action: 'delete', additions: 0, deletions: 10, diff: '-x', description: '' }] }
    const calls = fakeApi({
      'GET /api/projects/1/changes/5': () => mod,
      'POST /api/projects/1/changes/apply': (body) => { mod.approval_status = 'applied'; return { tests: { error: 'no tests' }, body } },
    })
    wrap(<Review projectId={1} modId={5} />)
    const apply = await screen.findByRole('button', { name: 'Apply this change' })
    expect(apply).toBeDisabled()
    await userEvent.click(screen.getByLabelText(/deletes files/))
    await userEvent.click(apply)
    expect(await screen.findByRole('button', { name: 'Undo this change' })).toBeInTheDocument()
    const sent = calls.find((c) => c.path === '/api/projects/1/changes/apply').body
    expect(sent).toEqual({ modification_id: 5, approve_deletions: true, run_tests: true })
    expect(await screen.findByText(/Change applied/)).toBeInTheDocument() // toast
  })
})

describe('settings', () => {
  const STATUS = { providers: [
    { name: 'gemini', display_name: 'Google Gemini', enabled: true, configured: true, available: true, is_local: false, cooldown_seconds: 0 },
    { name: 'together', display_name: 'Together AI', enabled: true, configured: false, available: false, is_local: false, cooldown_seconds: 0 },
    { name: 'ollama', display_name: 'Ollama (local)', enabled: true, configured: true, available: false, is_local: true, cooldown_seconds: 0 },
  ] }
  it('switches to the AI on your computer and saves it', async () => {
    const calls = fakeApi({
      'GET /api/ai/status': STATUS,
      'GET /api/ai/models': { providers: [{ provider: 'gemini', models: [{ id: 'gemini-2.5-flash' }] }] },
      'GET /api/ai/local': { editable: true, reason: null, ollama_url: 'http://localhost:11434', localai_url: 'http://localhost:1234/v1', ollama_enabled: true, localai_enabled: true },
      'GET /api/ai/selection': { provider: null, model: null, allow_external_providers: true },
      'PUT /api/ai/selection': (body) => body,
    })
    wrap(<Settings />, '/settings')
    expect(await screen.findByRole('radio', { name: /Online AI/ })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('radio', { name: /Google Gemini/ })).toBeInTheDocument()
    expect(await screen.findByText(/none of the connected services offers it free/)).toBeInTheDocument() // Llama 4, honestly
    await userEvent.click(screen.getByRole('radio', { name: /AI on your computer/ }))
    expect(screen.queryByRole('radio', { name: /Google Gemini/ })).toBeNull()
    expect(screen.getByRole('radio', { name: /Ollama \(local\)/ })).toBeInTheDocument()
    expect(screen.getByText(/No AI is running on your computer yet/)).toBeInTheDocument()
    expect(screen.getByLabelText('Ollama')).toHaveValue('http://localhost:11434')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true))
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ provider: null, model: null, allow_external_providers: false })
  })
  it('says why the AI on your computer is unavailable on a hosted server', async () => {
    fakeApi({
      'GET /api/ai/status': { providers: STATUS.providers.map((p) => (p.is_local ? { ...p, enabled: false } : p)) },
      'GET /api/ai/models': { providers: [{ provider: 'together', models: [{ id: 'meta-llama/Llama-4-Scout-Free' }] }] },
      'GET /api/ai/local': { editable: false, reason: 'server', ollama_url: null, localai_url: null, ollama_enabled: false, localai_enabled: false },
      'GET /api/ai/selection': { provider: null, model: null, allow_external_providers: true },
    })
    wrap(<Settings />, '/settings')
    expect(await screen.findByRole('radio', { name: /AI on your computer/ })).toBeDisabled()
    expect(screen.getByText(/runs on a server on the internet/)).toBeInTheDocument()
    expect(await screen.findByText(/meta-llama\/Llama-4-Scout-Free on Together AI/)).toBeInTheDocument()
  })
})

describe('sign up', () => {
  it('asks for the password twice and can show it', async () => {
    const calls = fakeApi({
      'POST /api/users/register': { status: 201, body: { id: 5 } },
      'POST /api/users/login': { access_token: 't', user: { id: 5, email: 'a@b.co' } },
    })
    let signedIn = null
    render(<Login onLogin={(u) => { signedIn = u }} />)
    await userEvent.click(screen.getByRole('button', { name: 'Create an account' }))
    await userEvent.type(screen.getByLabelText('Email'), 'a@b.co')
    await userEvent.type(screen.getByLabelText('Password'), 'long-enough-pass-1')
    await userEvent.type(screen.getByLabelText('Confirm password'), 'long-enough-pass-2')
    expect(screen.getByText(/not the same yet/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create account' })).toBeDisabled()
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password')
    await userEvent.click(screen.getAllByRole('button', { name: 'Show password' })[0])
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'text')
    expect(screen.getByLabelText('Confirm password')).toHaveAttribute('type', 'text')
    await userEvent.clear(screen.getByLabelText('Confirm password'))
    await userEvent.type(screen.getByLabelText('Confirm password'), 'long-enough-pass-1')
    expect(screen.getByText(/passwords match/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))
    await waitFor(() => expect(signedIn?.id).toBe(5))
    expect(calls.find((c) => c.path === '/api/users/register').body).toEqual({ email: 'a@b.co', password: 'long-enough-pass-1' })
  })
})
