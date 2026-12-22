# AI-Powered Application Builder & GitHub Code Modification Platform

A locally hosted platform that generates new applications from natural-language
prompts and modifies existing GitHub repositories, using free-tier AI providers
(Gemini, Groq, OpenRouter `:free` models) with local Ollama as a fallback.

> **Status: Phases 1–9 complete** (backend, generation, GitHub, modification, sandboxed execution
> and AI debugging, validation/documentation, POC frontend, market-ready frontend, and
> deployment readiness). Phase 9 makes the app *ready* to deploy but deploys nothing: every mode
> listens on this computer only. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
> See [docs/PROGRESS.md](docs/PROGRESS.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
> [docs/API.md](docs/API.md), [docs/BACKEND_TEST_REPORT.md](docs/BACKEND_TEST_REPORT.md) and
> [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

## Requirements (Windows)

| Tool | Needed for | Install |
|---|---|---|
| Python 3.11+ | backend (required) | https://www.python.org/downloads/windows/ (tick *Add to PATH*) |
| Git | GitHub features (Phase 3) | https://git-scm.com/download/win |
| Node.js 20+ | frontend; running Node projects without Docker | https://nodejs.org/ |
| Docker Desktop | isolated execution of generated/cloned code (recommended) | https://docs.docker.com/desktop/setup/install/windows-install/ |
| Ollama (optional) | local/private AI | https://ollama.com/download |
| Redis | not needed: jobs run in the backend's built-in local worker | — |

At least one AI provider is needed for AI features. Everything else works without one.

## Setup

```powershell
# from the project root
powershell -ExecutionPolicy Bypass -File scripts\setup_backend.ps1 -RunTests
```

This creates `backend\.venv`, installs `backend\requirements.txt`, copies
`backend\.env.example` to `backend\.env` (only if missing), migrates the SQLite
database and runs the unit tests.

### Configure free AI providers

Edit `backend\.env` and add any of:

| Variable | Where to get it (free) |
|---|---|
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey — use a project **without billing** to stay on the free tier |
| `GROQ_API_KEY` | https://console.groq.com/keys |
| `OPENROUTER_API_KEY` | https://openrouter.ai/keys (only zero-priced `:free` models are ever used) |
| `NVIDIA_API_KEY` | https://build.nvidia.com (sign in, then *Get API Key*; it starts with `nvapi-`). Free for development, with request-rate limits. Only chat models matching `NVIDIA_ALLOWED_MODEL_PATTERNS` are used (Llama 4 is first in that list, but on 2026-12-22 NVIDIA's catalog for this key had no Llama 4; it had Nemotron, Qwen, Kimi, GLM, MiniMax and Gemma). A "payment required" answer is never retried as paid use. Note: NVIDIA's terms allow this free use for development and testing, not for production services. |
| `TOGETHER_API_KEY` | https://api.together.ai/settings/api-keys. Free use: only Together's own free models (the name ends in `-Free` *and* every price is zero; a zero price alone means "rented server only"). **Paid use:** `TOGETHER_PAID_MODELS` lists paid models by exact name (comma-separated). By default it is `deepseek-ai/DeepSeek-V4.1-Flash-1214` ($0.24 in / $0.96 out per million tokens on 2026-12-22); set it empty for free models only. A listed model is used only if Together shows a pay-per-request price for it, only after every free service has failed, and within the daily request budget (`together=100`). It is marked "paid" in Settings. On 2026-12-22 Together's dashboard showed no pay-per-request price for Llama 4 (n/a), so Llama 4 there needs a rented server and is not supported. |

The default order is Gemini, Groq, NVIDIA, Together, Ollama, other local AI, then OpenRouter (`AI_PROVIDER_PRIORITY`).

**Llama 4 first.** On any service that offers a Llama 4 model free, that model is tried first
(`AI_PREFERRED_MODEL_PATTERNS=*llama-4*,*llama4*`; set it empty to switch this off). Settings shows
whether any connected service offers it free right now. When this was written (2026-12-22), Groq's free list
did not include Llama 4 (Groq retired it from free use in July 2026). Checked live on 2026-12-22 with real keys: NVIDIA, Together and OpenRouter
offered no free Llama 4 either. The app will pick it up automatically if one of them adds it. It can always run on your own
computer with Ollama (`ollama pull llama4`), but that needs a powerful computer.

**AI on your computer.** In Settings, under *Where should the AI run?*, choose *Online AI* (the
connected cloud services) or *AI on your computer*. With *AI on your computer*, no text or code
leaves your machine. Two kinds are supported:
- Ollama, at `OLLAMA_BASE_URL`, default http://localhost:11434.
- Any OpenAI-compatible local server, at `LOCALAI_BASE_URL`, default http://localhost:1234/v1. Examples: LM Studio,
  llama.cpp's `llama-server` (http://localhost:8080/v1), Jan or vLLM.

Both addresses can be changed from Settings. They must be on this computer or the local network
(loopback, private ranges, `*.local`, `host.docker.internal`). Internet and link-local addresses are
refused. Changing them from Settings is switched off on a hosted server (`ENVIRONMENT=production`;
override with `ALLOW_LOCAL_AI_SETTINGS`). A server on the internet can't reach your computer anyway,
so on Render this option is shown as unavailable, with the reason.

```powershell
# after installing Ollama; on 8 GB RAM prefer a small model
ollama pull qwen2.5-coder:1.5b
```

Keys stay in `backend\.env`. They are never returned by the API, never sent to
the frontend and are redacted from logs.

## Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

The script checks Python/Node/Git/Docker, starts the backend in a new window, waits for
`/api/health`, prints each AI provider's live status, installs the frontend dependencies on first
start (`npm install`), starts the Vite dev server in a second window and shows the URLs.
Background jobs (generation, cloning, modification, execution) run in the backend's built-in
local worker, so there is no separate worker window. Use `-NoFrontend` to start only the backend,
and `-Port 8010` if port 8000 is taken.

**Production mode** (one process, one address):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Production
```

This builds the web app once (`npm run build`) and starts the backend with `SERVE_FRONTEND=true`,
so http://localhost:8000 serves the app, the API and the API docs together. The container form
(`docker compose up --build`, published on 127.0.0.1 only) is described in
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

| URL | What |
|---|---|
| http://localhost:5173 | The app (development mode; `-Production`: http://localhost:8000) |
| http://localhost:8000 | Backend API |
| http://localhost:8000/docs | Interactive API docs |

Frontend only (manual, backend must be running):

```powershell
cd frontend
npm install      # first time
npm run dev      # http://localhost:5173, proxies /api to 127.0.0.1:8000
```

Backend only (manual):

```powershell
cd backend
.venv\Scripts\python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --reload
```

- API: http://localhost:8000
- Interactive API docs: http://localhost:8000/docs (click **Authorize** and paste a token from `/api/users/login`)

## Generate an application (API)

Use http://localhost:8000/docs, or PowerShell:

```powershell
$B = "http://127.0.0.1:8000"
Invoke-RestMethod "$B/api/users/register" -Method Post -ContentType application/json -Body '{"email":"me@example.com","password":"choose-a-passw0rd"}'
$t = (Invoke-RestMethod "$B/api/users/login" -Method Post -ContentType application/json -Body '{"email":"me@example.com","password":"choose-a-passw0rd"}').access_token
$H = @{ Authorization = "Bearer $t" }

$body = '{"prompt":"A Python command-line to-do manager with add, list, done and delete commands, JSON storage and pytest tests","clarification_mode":"ask"}'
$g = Invoke-RestMethod "$B/api/projects/generate" -Method Post -Headers $H -ContentType application/json -Body $body
Invoke-RestMethod "$B/api/jobs/$($g.job_id)" -Headers $H          # status/progress (repeat until finished)
Invoke-RestMethod "$B/api/jobs/$($g.job_id)/logs" -Headers $H     # progress log
Invoke-RestMethod "$B/api/projects/$($g.project.id)/generation" -Headers $H   # spec, plan, files, validation
```

| Endpoint | Purpose |
|---|---|
| `POST /api/projects/generate` | Start a generation (returns `job_id` immediately) |
| `POST /api/projects/{id}/generate/clarify` | Answer clarification questions and continue |
| `POST /api/projects/{id}/generate/retry` | Resume a failed/cancelled run from its last completed stage |
| `GET /api/projects/{id}/generation` | Requirements, architecture, file plan, per-file status, validation report, run/test instructions |
| `GET /api/projects`, `GET /api/projects/{id}` | List / inspect projects |
| `GET /api/projects/{id}/files`, `.../files/content?path=` | Browse generated files |
| `GET /api/projects/{id}/conversations` | Prompt history |
| `DELETE /api/projects/{id}?confirm=<project name>` | Delete project and its files (explicit confirmation) |
| `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/logs` | Job status and progress log |
| `GET /api/jobs/{id}/events` | Live progress (Server-Sent Events) |
| `POST /api/jobs/{id}/cancel` | Cancel a running job |

Generated projects are written to `workspaces/generated_projects/u<user>/<id>-<name>/`.
Generated code is **never executed** during generation; it is statically validated.
Run it afterwards with the execution API below.

## Connect a GitHub repository (API)

The repository is cloned **read-only in practice**: the platform never pushes (the clone's push URL
is disabled) and never modifies the remote.

```powershell
# public repository (no token needed)
$c = Invoke-RestMethod "$B/api/github/connect" -Method Post -Headers $H -ContentType application/json `
      -Body '{"repository_url":"https://github.com/pallets/itsdangerous"}'
Invoke-RestMethod "$B/api/jobs/$($c.job_id)" -Headers $H                 # repeat until finished
Invoke-RestMethod "$B/api/github/$($c.project.id)/summary" -Headers $H    # languages, frameworks, entry points, routes, models, AI overview

# private repository: fine-grained read-only token; cloud AI only with explicit consent
$body = '{"repository_url":"https://github.com/me/private-app","token":"github_pat_...","save_token":false,"allow_external_ai":false}'
```

| Endpoint | Purpose |
|---|---|
| `POST /api/github/connect` | Validate URL, check access, choose branch, clone, analyse (background job). Body: `repository_url` (https or SSH, `/tree/<branch>` accepted), `branch`, `token`, `save_token`, `name`, `allow_external_ai`, `local_only`, `ai_summary` |
| `GET /api/github/{id}/status?check_remote=true` | Clone state, HEAD, local changes, recent commits; optionally whether GitHub has newer commits |
| `GET /api/github/{id}/structure?path=&max_depth=` | Directory tree with language and category per file |
| `GET /api/github/{id}/summary` | Structured analysis + AI narrative |
| `GET /api/github/{id}/file?path=` | Index entry for one file: functions, classes, components, imports, routes, models |
| `POST /api/github/{id}/reanalyze` | Re-scan the local clone (no network) |
| `DELETE /api/github/{id}/token` | Forget a saved token |

Clones go to `workspaces/github_projects/u<user>/<id>-<owner>-<repo>/`.
Private repositories are **local-AI only** unless `allow_external_ai` is true; even then the AI
receives the structured analysis and a README excerpt, never the source files.
SSH URLs use this machine's SSH keys (GitHub's host keys are pinned).

## Modify a project (API)

Works on GitHub projects and on generated projects. The flow is: **propose → review → apply →
(optionally) revert**. Nothing in the project changes until you apply, and nothing is ever pushed.

```powershell
$m = Invoke-RestMethod "$B/api/projects/4/modify" -Method Post -Headers $H -ContentType application/json `
      -Body '{"prompt":"Throw a TypeError when the maxAge option is negative"}'
Invoke-RestMethod "$B/api/jobs/$($m.job_id)" -Headers $H                          # repeat until finished
$c = Invoke-RestMethod "$B/api/projects/4/changes/$($m.modification.id)" -Headers $H   # plan, files, diffs, validation, requires
Invoke-RestMethod "$B/api/projects/4/changes/apply" -Method Post -Headers $H -ContentType application/json `
      -Body "{`"modification_id`":$($m.modification.id)}"                            # add approve_* flags listed in requires
Invoke-RestMethod "$B/api/projects/4/changes/revert" -Method Post -Headers $H -ContentType application/json `
      -Body "{`"modification_id`":$($m.modification.id)}"
```

| Endpoint | Purpose |
|---|---|
| `POST /api/projects/{id}/modify` | Start a modification (background job). Body: `prompt`, optional `provider`, `model`, `local_only` |
| `GET /api/projects/{id}/changes?status=` | List modifications |
| `GET /api/projects/{id}/changes/{mid}` | Plan, relevant files, per-file diffs and flags, validation report, warnings, `requires` |
| `GET /api/projects/{id}/changes/{mid}/diff` | The whole proposal as one unified diff (`text/x-diff`) |
| `POST /api/projects/{id}/changes/apply` | Apply a pending proposal: checkpoint tag + local commit. Body: `modification_id`, and `approve_deletions` / `approve_replacements` / `accept_validation_errors` when listed in `requires` |
| `POST /api/projects/{id}/changes/reject` | Discard a pending proposal |
| `POST /api/projects/{id}/changes/revert` | Restore the exact previous file contents, as a new local commit |
| `GET /api/projects/{id}/history?limit=` | Local git history, with the modification id of AI commits |
| `GET /api/projects/{id}/history/{commit}/diff` | Diff of one commit |

Rules the engine enforces:
- Existing files are changed with small targeted edits, never regenerated.
- Deleting a file, or rewriting most of one, needs explicit approval.
- Applying is refused if a target file changed since the proposal, or has uncommitted changes.
- Every apply creates a checkpoint tag `ai-checkpoint-<id>` and one local commit, and touches only
  the proposed files.
- Tests related to the change are identified; they run only when you apply with
  `"run_tests": true` (or call `POST /api/projects/{id}/test`).
- Limit: `MAX_MODIFICATIONS_PER_DAY` (15) per user.

## Run, test and debug a project (API)

Code is always executed in a **sandbox copy** (`workspaces/execution/p<id>/work`), never in the
project folder. Two backends:

- **Docker** (preferred, used automatically when Docker Desktop is running): no network (except
  during an approved install), read-only root filesystem, non-root user, all capabilities dropped,
  memory/CPU/process limits, no Docker socket.
- **Host** (fallback when Docker is not running): a restricted process inside a Windows Job Object
  (memory and process-count limits, whole tree killed on timeout) with a minimal environment that
  contains no secrets. It has **no network or filesystem isolation**, so every request must say
  `"allow_host_execution": true`. Set `EXECUTION_ALLOW_HOST=false` to forbid it.

```powershell
Invoke-RestMethod "$B/api/projects/1/environment" -Headers $H        # backend, components, commands, install steps
# 1. install dependencies (explicit approval; the response lists the steps if approve is missing)
$i = Invoke-RestMethod "$B/api/projects/1/install" -Method Post -Headers $H -ContentType application/json -Body '{"approve":true}'
# 2. tests / lint / run
$t = Invoke-RestMethod "$B/api/projects/1/test" -Method Post -Headers $H -ContentType application/json -Body '{}'
Invoke-RestMethod "$B/api/projects/1/executions/$($t.execution.id)" -Headers $H   # status, exit code, stdout/stderr, results, analysis
Invoke-RestMethod "$B/api/projects/1/run" -Method Post -Headers $H -ContentType application/json -Body '{"command":"python:todo.py","args":["list"],"timeout_seconds":60}'   # command keys come from /environment
# 3. AI-assisted fix for a failed execution -> a normal modification proposal to review
$d = Invoke-RestMethod "$B/api/projects/1/debug" -Method Post -Headers $H -ContentType application/json -Body "{`"execution_id`":$($t.execution.id)}"
# review GET /changes/<id>, then apply and re-run the failing command:
Invoke-RestMethod "$B/api/projects/1/changes/apply" -Method Post -Headers $H -ContentType application/json -Body "{`"modification_id`":$($d.modification.id),`"run_tests`":true}"
```

| Endpoint | Purpose |
|---|---|
| `GET /api/projects/{id}/environment` | Execution backend status, detected components (Python/Node), commands, install steps |
| `POST /api/projects/{id}/install` | Install dependencies; needs `"approve": true` |
| `POST /api/projects/{id}/run` | Run the app or a script. Body: `command`, `args`, `port`, `timeout_seconds`, `component` |
| `POST /api/projects/{id}/test` | Run tests (`"kind": "lint"` runs the linter instead) |
| `GET /api/projects/{id}/status` | Active execution and the latest of each kind |
| `GET /api/projects/{id}/logs` | Execution history |
| `GET /api/projects/{id}/executions/{eid}` | One execution: output, exit code, parsed test results, error analysis |
| `GET /api/projects/{id}/executions/{eid}/log` | Full log file |
| `POST /api/projects/{id}/executions/{eid}/stop` | Stop it (kills the whole process tree / container) |
| `POST /api/projects/{id}/debug` | AI analyses a failed execution and proposes a fix (not applied) |

Limits: one execution per project at a time; timeouts (`EXECUTION_*_TIMEOUT_SECONDS`); at most
`MAX_CORRECTION_ATTEMPTS` (3) AI fix attempts per failure chain. Live progress of any execution is
available at `GET /api/jobs/{job_id}/events`.

## The app (frontend)

A user-facing React + Vite interface written in plain language, with no technical details
(screenshots in [docs/screenshots](docs/screenshots)):

- **Home**: describe an app and click *Build my app*, or paste a GitHub link to *improve an
  existing project*. Your projects appear as cards, with search and an All / Built / Imported
  filter.
- **Build an app**: example ideas, plus *More options*: a project name (otherwise the AI names
  the app), *Ask me questions first*, and *private* (on-device AI only).
- **Improve a project**: a GitHub link, plus options for the branch, a token for private
  repositories (it can be saved, encrypted), consent before private code goes to a cloud AI, and
  on-device AI only.
- **Project page**:
  - Tabs: *Overview*, *Code*, *Make a change* (review, apply, discard, undo), *Test it* (with
    *Fix it with AI* when something fails), and *History*.
  - *Try your app* (on the Overview of a built app): a static site opens at once; a web app is
    started (libraries are installed first if needed), runs for up to 15 minutes, and opens in a
    frame on the page or in a new tab; a command-line app runs with your input and shows what it
    printed. The app is reached through a signed link (`/preview/<token>/`, valid for the run, or 2 hours
    for a static site). The page is served with `Content-Security-Policy: sandbox`, so the app's code
    cannot read your sign-in or call this app's API as you, and your cookies and sign-in header are not
    sent to it. Root-relative links in its pages are rewritten to the preview, and a Vite dev server is
    started with `--base` set to the preview link. Known limit: an app that changes the browser address
    itself (for example client-side routing to `/about`) can leave the preview.
  - Buttons: *Rename*, *Download* (a zip of the project), and *Delete* (you type the name to
    confirm).
- **Sign up**: you type the password twice. The account can't be created until both boxes match, and an eye
  button shows or hides what you typed.
- **Settings**:
  - *AI assistant*: Automatic, or one free service and model; *Keep everything on this
    computer*; *Say hello to the AI*.
  - *Usage*: AI requests today, per service.
  - *Account*: your details and change password.
- **Introduction page** at `/`: a scrollable page that explains the app (an animated demo of a
  build, three steps, features, privacy and safety). *Open the app* leads to `/app`.
- **Look and feel** (styled after Linear: sidebar, list rows, line icons):
  - colours (chosen by the user): **Hellblau** `#A0BEDA` (light blue) and **Schokobraun** `#34211B`
    (chocolate brown) as the two bold colours, with light blue leading (sidebar, glows, headline
    emphasis, tabs, the privacy band, the light theme's paper); **Coral** `#F27652` as the bright
    accent for main buttons; serif italic for emphasis in headlines;
  - logo: a light-blue loop (build, test, improve) with a coral spark where it opens, on a
    chocolate tile; also the browser-tab icon;
  - interactive visuals: a dot field that reacts to the cursor on the home and introduction pages,
    a soft light that follows the cursor across cards and rows, click ripples, sliding tab and
    filter indicators, and a small burst when every check passes;
  - a **resizable sidebar**: drag its right edge (200–420 px), double-click to reset, or focus it and
    use the arrow keys; the width is remembered;
  - a dark and a light theme (dark by default; switch with ☀/☾);
  - **Ctrl+K quick search** to jump to any project or screen;
  - live progress with a timer, steps and tips, and a results ring for test runs.

  The motion switches off when the system asks for reduced motion.
- Also: notifications, friendly empty and error states, a page-not-found page, keyboard focus
  styles and a skip link, and a layout that works on a phone.

There is no sign-in screen in local demo mode. With `DEMO_AUTO_LOGIN=true` in `backend\.env`, the
app uses a built-in demo user; this works on this computer only, never in production. Set it
to `false` to show the sign-in and create-account page. API keys never reach the browser.

### On phones and tablets

The app works from about 360 px wide upward:
- The side menu becomes a drawer, opened from the top bar.
- The project tabs fit in one row, with short names under their icons.
- Opening a file on the Code tab scrolls to it.
- Form fields use 16 px text, so phones don't zoom in when you tap one.
- Buttons get larger tap areas on touch screens, and keyboard-shortcut hints are hidden there.
- No page scrolls sideways at 360, 375 or 768 px (checked in a browser).

## Tests

```powershell
cd backend
.venv\Scripts\python -m pytest              # unit tests (mocked AI, no network)
.venv\Scripts\python -m pytest -m integration -v -s   # LIVE tests against your configured providers
.venv\Scripts\python -m pytest -m integration -k live_generation -v -s   # LIVE end-to-end app generation (~10-25 AI requests)
.venv\Scripts\python -m pytest -m integration -k live_github -v -s       # LIVE clone + analysis of real public GitHub repositories
.venv\Scripts\python -m pytest -m integration -k live_modification -v -s # LIVE modify + apply + revert of a cloned repo (~10 AI requests)
.venv\Scripts\python -m pytest -m integration -k live_execution -v -s    # LIVE Docker + host execution, cloned repo tests, AI debug loop (~10 min)
```

Frontend tests (Vitest + Testing Library; the backend is faked, no network):

```powershell
cd frontend
npm test
```

Unit tests mock the provider HTTP APIs using their real response shapes.
Integration tests call the real providers and skip any that aren't configured.
GitHub unit tests clone a local fixture repository with real git (git's `insteadOf` maps the
github.com URL to it) and mock only the GitHub REST API.

## Database migrations

```powershell
cd backend
.venv\Scripts\python -m alembic upgrade head                               # apply
.venv\Scripts\python -m alembic revision --autogenerate -m "describe change"  # after editing models
```

The backend also applies pending migrations at startup (`AUTO_MIGRATE=true`).

## Project layout

```
backend/
  app/
    main.py            app factory (wiring only)
    api/               HTTP routers: health, users, ai, generation, projects, jobs, github, modifications,
                       execution (+ deps)
    core/              config, security, credentials (token encryption), exceptions, logging (secret redaction),
                       frontend (serves the built app when SERVE_FRONTEND=true)
    database/          engine/session, Alembic migrations
    models/            SQLAlchemy models (users, projects, generations, repositories + code index,
                       conversations, modifications, executions, usage, jobs + job events, AI preferences)
    schemas/           Pydantic request/response models
    services/llm/      provider abstraction + Gemini/Groq/Ollama/OpenRouter, manager, registry, usage
    services/generation/  prompt analysis, requirements, architecture, file planning,
                       code generation, static validator, pipeline orchestration
    services/github/   URL/branch validation, GitHub API client, hardened git runner, connect workflow
    services/code_analysis/  scanner, Python (ast) + JS/TS (tree-sitter) analyzers, dependency and
                       framework detection, code index + structured summary, context retrieval
    services/modification/  planner, edit-block patch generator, change validator, diffs,
                       git checkpoints/commits/rollback, request-size budgeting, orchestration
    services/execution/  project detection, sandbox copy, Docker manager, Windows Job Object process
                       runner, test/lint result parsers, error analyzer, execution + debug orchestration
    services/jobs/     SQLite-backed job store + in-process job runner
    utils/             safe file operations, language detection, system tool detection
  tests/unit/          mocked tests      tests/integration/  live provider tests
frontend/              React + Vite app (src/pages, src/components, src/api.js, src/test)
scripts/               setup_backend.ps1, start.ps1, export_api_docs.py (regenerates docs/API.md)
workspaces/            generated_projects/, github_projects/, execution/
Dockerfile, docker-compose.yml   local-only container (127.0.0.1); see docs/DEPLOYMENT.md
docs/                  PROGRESS.md, ARCHITECTURE.md, API.md, openapi.json, DEPLOYMENT.md,
                       BACKEND_TEST_REPORT.md, KNOWN_LIMITATIONS.md
```


## Email confirmation and password reset (Brevo)

Set `BREVO_API_KEY` and `EMAIL_FROM_ADDRESS` (a sender address confirmed in Brevo; free plan: 300 emails a day).
Then a new account gets a "Confirm your email" link and can sign in only after opening it (it works for 24 hours;
"Send the confirmation email again" is on the sign-in page), and "Forgot password?" emails a one-time link that
works for 60 minutes. The answers never reveal whether an email has an account. Without these settings, sign-up
works as before, with no email step. Accounts that existed before this was added count as confirmed.

## AI on your computer, from the online app

A server on the internet can't reach `localhost` on a visitor's computer, but the visitor's browser can. When
"AI on your computer" is chosen on a server (`BROWSER_AI_ENABLED`, on by default in production), the open tab
collects that user's AI requests from the server, passes each one to Ollama or LM Studio on their computer, and
sends the answer back. Requests go only to the user they belong to. The local AI must allow the site: for Ollama,
set `OLLAMA_ORIGINS` to the site's address and restart it; for LM Studio, turn on "Enable CORS". The steps are in
Settings → AI assistant. Keep the tab open while an app is built or changed. Safari doesn't allow this; Chrome,
Edge and Firefox do (Chrome may ask to allow access to devices on your local network).
