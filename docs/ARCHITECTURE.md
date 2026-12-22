# Architecture (as of Phase 7)

## Layers

```
HTTP (FastAPI routers in app/api)        thin: validation, auth, response shaping
        │
Services (app/services)                  all business logic; no FastAPI imports
        │   └── llm/ProviderManager      the ONLY way any code reaches an AI model
        │
Persistence (app/models, app/database)   SQLAlchemy 2 + SQLite (WAL, FK on), Alembic migrations
```

`create_app(settings)` builds one isolated application: its own `Database`,
`UsageTracker`, `ProviderManager`, JWT secret and rate limiter, all stored on
`app.state`. There are no module-level singletons, so tests run each app
against a temporary database. Uvicorn runs it with `--factory`.

## AI provider layer (`app/services/llm`)

| Module | Responsibility |
|---|---|
| `base_provider.py` | `BaseProvider` interface, request/result/stream contracts, HTTP→`ProviderError(kind)` mapping |
| `gemini_provider.py`, `groq_provider.py`, `openrouter_provider.py`, `ollama_provider.py` | raw REST adapters via `httpx` (no vendor SDKs) |
| `openai_compatible.py` | shared chat-completions code for Groq and OpenRouter |
| `model_registry.py` | discovers and caches **free** models per provider; resolves default/requested model |
| `provider_manager.py` | routing, retries, cooldowns, budgets, fallback, local-only, JSON output, streaming, usage recording |
| `usage_tracker.py` | one DB row per request actually sent (success or failure); budget counts |
| `selection.py` | per-user saved provider/model and external-provider consent → `AIContext` |

### Request flow (`ProviderManager.complete`)

1. Build candidates. The preferred provider comes first, then the others in
   `AI_PROVIDER_PRIORITY` order, but only if fallback is allowed.
2. Skip a candidate if it is unconfigured, cooling down, over its daily
   application budget, or external while the request is local-only. Every skip
   is recorded with its reason.
3. Resolve the model. It must appear in the provider's discovered free-model
   list, so a paid or unknown model is never sent.
4. Call the provider. If no model is pinned, up to `AI_MAX_MODELS_PER_PROVIDER`
   free models are tried in turn, each with at most `AI_MAX_RETRIES` retries:
   - **500, connection error or invalid response:** retry the same model with
     exponential backoff and jitter.
   - **Timeout, 503 "overloaded" or bad request:** switch to the next model at once.
     Timed-out/overloaded models are also skipped for `AI_OVERLOAD_COOLDOWN_SECONDS`
     (60 s) so following requests do not rediscover the same overload (added in Phase 2).
   - **429 with a short Retry-After:** wait for it, then retry. Otherwise start
     a cooldown and move on.
   - **Daily quota exhausted, or OpenRouter 402:** long cooldown with no retry.
   - **Where cooldowns apply:** per model for Gemini and Groq, whose quotas are
     per model, so the next model is tried. Provider-wide for OpenRouter, whose
     free limit covers the account, so the next provider is tried.
   - **Auth error:** move to the next provider.
5. Record usage for every attempt.
6. Return the first usable result. If none succeeds, raise `AIUnavailableError`
   (HTTP 503) listing every attempt and skip. Non-AI endpoints are unaffected.

### Free-only guarantees

- **OpenRouter:** a model is listed only if every pricing component is 0.
  HTTP 402 is treated as a hard stop.
- **Gemini:** only models matching `GEMINI_ALLOWED_MODEL_PATTERNS` (default
  `gemini-*flash*`) are listed. Free-tier status ultimately depends on the key's
  project having no billing account, as documented in `.env.example`.
- **Groq:** the free plan covers its listed chat models. Speech and guard
  models are excluded.
- **Budgets:** `AI_PROVIDER_DAILY_REQUEST_BUDGET` caps requests per provider per
  UTC day.

### Privacy

`AIContext.local_only` restricts routing to local providers (Ollama). It is set
when the request asks for it, when the project is marked `local_only`
(sensitive repository), or when the user saved `allow_external_providers=false`.
If no local provider is available, the request fails. It is never silently sent
to an external provider.

## Security (Phase 1 scope)

- Passwords use stdlib scrypt (N=2¹⁴, r=8, p=1) with a random salt and
  constant-time comparison. Logins for unknown emails take the same time as
  wrong passwords.
- Access tokens are HS256 JWTs with exp, iat and type claims. The secret comes
  from `JWT_SECRET_KEY`. In development a random secret is generated if it's
  unset; in production it is required.
- Login and registration are rate-limited per client IP.
- Secrets are stored as `SecretStr`. The Gemini key travels in a header, never
  in the URL. A log filter redacts configured secrets and known key formats.
  Provider error messages are scrubbed before they reach API responses.
- Responses are validated by Pydantic schemas, so password hashes and keys are
  never serialised.
- The request database session commits **before** the response is sent
  (`Depends(get_session, scope="function")`). FastAPI's default would commit after
  the response, so a client could be told "deleted" before the deletion was saved.

## Background jobs (`app/services/jobs`)

- `JobStore` keeps job state in SQLite: status, progress 0-100, result, error,
  a cancellation flag and an append-only `job_events` log.
- `LocalJobRunner` runs jobs as asyncio tasks inside the API process, with a
  global concurrency limit (`MAX_CONCURRENT_GENERATION_JOBS`, extra jobs wait
  as `queued`). AI calls are network I/O, so jobs do not block API requests;
  validation runs in a worker thread.
- **Why not Redis/RQ now:** Redis is not installed on this machine and RQ's
  default worker needs `os.fork` (unavailable on Windows). The spec allows a
  local fallback worker; the `JobRunner` interface (`submit`/`cancel`/`shutdown`)
  lets an RQ runner be added later without touching the API or pipeline.
- Cancellation sets the DB flag and cancels the task, interrupting an in-flight
  AI call. Jobs left `queued`/`running` by a stopped server are marked `failed`
  ("Interrupted") at startup, never left looking alive.
- Progress: `GET /api/jobs/{id}` (poll), `/logs` (event list), `/events` (SSE).

## Generation pipeline (`app/services/generation`)

```
prompt ─► prompt_analyzer (normalise, length/content checks; no AI request spent on bad input)
       ─► requirement_extractor   AI → RequirementAnalysis   ─┐ "ask" mode + essential
       ─► (clarification pause: project status needs_input) ◄─┘ questions → wait for answers
       ─► architecture_generator  AI → ArchitecturePlan (stack, modules, schema, API, deps, run/test commands)
       ─► file_planner            AI → FileManifest; dedupe, add missing requirements.txt/package.json,
                                  topological order (Kahn) over depends_on, cycles broken by generation_order
       ─► code_generator          ONE AI request per file; prompt = requirements + architecture + file plan
                                  + full text of its dependencies + outlines of other written files
       ─► file_utils              safe write inside the project folder (atomic, size-limited)
       ─► project_validator       static checks only (see below)
       ─► correction loop         per failing file: current content + exact errors → AI → rewrite;
                                  re-validate; at most MAX_CORRECTION_ATTEMPTS rounds; stops early if
                                  a round changes nothing
```

- Every stage result is stored on the `generations` row immediately, so a
  failed/cancelled run resumes (`/generate/retry`) without repeating finished
  stages or files (`GENERATION_MAX_RESUMES`).
- Final status: `succeeded` only if validation has no errors;
  `validation_failed` if errors remain after the correction budget. Writing
  files alone never counts as success.
- AI output contracts are Pydantic models whose validators reject unsafe paths
  and non-registry dependencies; the provider manager's repair loop feeds the
  error back to the model, and the run fails if it still does not comply.

### Static validator (never executes generated code)

| Check | How |
|---|---|
| Structure | every planned file exists and is non-empty; entry point exists |
| Python syntax | `compile()` without `exec`, then `ast` |
| Python imports | local modules resolved from the importer's folder or any ancestor; imported names must exist in the target module; relative imports resolved; third-party imports must be declared (import→distribution map, extras, transitive-dependency warnings) |
| JavaScript | `node --check` (parse only) for .js/.mjs/.cjs; relative, root-relative (Vite) and bare imports resolved against files and the nearest package.json |
| HTML / CSS / JSON / TOML | asset references resolved; CSS brace balance; JSON/TOML parsing; package.json source and install-script checks |
| Dependency sources | git/URL/path/pip-option lines rejected |
| Secrets | API-key / private-key patterns flagged |
| Tests | detected and reported; executed only by the Phase 5 sandbox |

JSX, TypeScript and TSX are parsed with Tree-sitter (also plain JS when Node is
missing); a parse error is reported with its line.

### File safety (`app/utils/file_utils.py`)

AI-proposed paths must be relative, stay inside the project after resolving
links/junctions, avoid Windows-reserved names and invalid characters, avoid
`.git`/`node_modules`/virtualenv folders, and not be executables or scripts
(`.exe`, `.bat`, `.ps1`, ...). Writes are atomic and size-limited. Deletion only
happens strictly inside the workspace folder and requires `confirm=<name>`.

## GitHub integration (`app/services/github`)

Connect workflow (one background job, `github_connect`):

1. **Validate** (`repo_url.py`): only `github.com` over https or SSH; credentials, ports,
   query strings and extra path segments are rejected; `/tree/<branch>` URLs give a branch.
   Branch names follow git's ref rules and may not start with `-` (no option injection).
   Tokens must match `[A-Za-z0-9_]{20,255}`.
2. **Check access** (`github_api.py`): `GET /repos/{owner}/{repo}` gives visibility, default
   branch and size. 401/404 fail with a clear message (with a token hint). A rate limit or outage
   is not fatal: git is asked directly. Oversized repositories (`GITHUB_MAX_REPO_MB`) are refused
   before cloning.
3. **Privacy**: a private repository without `allow_external_ai` makes the project `local_only`
   (only Ollama may see it, see *Privacy* above).
4. **Branches** (`git ls-remote --symref`): default branch and all branch names; the requested
   branch must exist (error lists the available ones), otherwise default → main/master.
5. **Clone** (`repository_manager.py`): `--single-branch --no-tags --no-recurse-submodules
   --depth 50`, then the analysis below. Partial clones are removed on failure or cancel;
   a finished clone never is.

Git hardening (every git process):

| Risk | Measure |
|---|---|
| Token leakage | Token sent as an HTTP header through `GIT_CONFIG_*` environment variables: never on the command line, in the URL, in `.git/config` or logs. Saved only on request, Fernet-encrypted (`core/credentials.py`). |
| Malicious repository content | `core.symlinks=false`, `protocol.file/ext=never`, no submodules, `core.fsmonitor=false`, Git LFS smudge off, no hooks run (clone only). |
| Inherited environment | `GIT_*`, askpass and VS Code git variables dropped; `GIT_TERMINAL_PROMPT=0`, `credential.helper=` (no credential manager pop-ups). |
| SSH | `BatchMode`, `StrictHostKeyChecking=yes` against GitHub's pinned host keys (checked against api.github.com/meta); the known_hosts path is quoted for both the shell and ssh. |
| Hangs / huge repos | Timeouts, cancel flag, on-disk size watch during clone (scandir, no file handles), Windows process-tree kill (`taskkill /T`). |
| Accidental push | `remote.origin.pushurl` set to `no-push://…`; `status` reports `push_disabled`. |

GitPython is used only for local reads (HEAD, status, recent commits); every `Repo` is closed so
its helper processes do not keep pack files locked on Windows.

## Codebase understanding (`app/services/code_analysis`)

| Step | Module | How |
|---|---|---|
| Scan | `project_scanner.py` | Recursive walk skipping `.git`, `node_modules`, `__pycache__`, virtualenvs, `dist`, `build`, `coverage`, caches. Binary detection (NUL bytes), line counts, sha1. Each file gets a language and a category: source, test, config, dependency, docs, asset, binary, other. Files over `ANALYSIS_MAX_FILE_BYTES` are listed but not parsed. |
| Python | `code_analyzer.py` | `ast`: functions, classes, methods, imports; FastAPI/Flask routes including `APIRouter(prefix=)` / `Blueprint(url_prefix=)`; Django `urls.py`; models (SQLAlchemy, Django, Flask-SQLAlchemy, SQLModel `table=True`, MongoEngine); entry hints (`__main__`, `FastAPI()`, `uvicorn.run`). |
| JS / TS / JSX / TSX | `code_analyzer.py` + `tree_sitter_support.py` | Tree-sitter: functions, React components (capitalised functions returning JSX), classes, methods, interfaces/types/enums; `import`, `require`, re-exports; Express and NestJS routes; Mongoose, Sequelize, TypeORM models; entry hints (`createRoot`, `.listen`, `createApp`). |
| Prisma | `code_analyzer.py` | `model X {}` blocks. |
| Dependencies | `dependency_analyzer.py` | requirements*.txt, pyproject (PEP 621, Poetry, scripts), Pipfile, package.json (deps, scripts, main). Frameworks from dependency tables and marker files (Dockerfile, compose, CI, Tailwind…), each with evidence. |
| Structure | `dependency_analyzer.py` | Internal import graph (Python dotted/relative imports, JS relative imports; a package folder such as `require('..')` resolves through its `package.json` `main`) → most-imported "core" files. |
| Summary | `code_indexer.py` | Stats, primary language, frameworks, dependency files, ranked entry points with reasons, config files, API routes, database models, modules, core files, tests, docs, syntax errors, notes. Routes/models/entry hints in test files are left out (counted in notes). |

Each file's symbols, imports and facts are stored in `code_files` for Phase 4 context retrieval.
An optional AI narrative (`CodebaseNarrative`) is written from the summary and a README excerpt.
Both are labelled as untrusted data in the prompt, and source files are never sent.
If the AI fails, the connection still succeeds and the error is stored.

New languages: add an extension in `language_detector.py` and an analyzer in `ANALYZERS`.
Without one, a file is still counted and classified (`parse_status = unsupported`).

## Modification engine (`app/services/modification`)

One modification = one background job that produces a **proposal**; applying and reverting are
separate, synchronous requests that hold a per-project lock.

| Stage | Module | What happens |
|---|---|---|
| Prepare | `rollback_service.py` | A generated project without git gets `git init` and a commit "Initial state (before AI modifications)". The project is re-indexed at the current HEAD. |
| Retrieve | `code_analysis/context_retriever.py` | Ranks files against the prompt (below) and builds a compact repository map (one line per file with its main symbols). |
| Plan | `change_planner.py` | The AI returns a `ModificationPlan` (JSON): summary, approach, conventions, files to create/modify/delete, tests, risks. It may ask to read up to 10 more files once. `finalize_plan` checks the plan against the repository: paths exist (or not, for creates), no lock files, no binary or oversized targets, case-only mismatches refused, at most `MODIFICATION_MAX_FILES` files. |
| Edit | `patch_generator.py` | One AI request per file. Existing files get **SEARCH/REPLACE edit blocks**, applied exactly; then ignoring trailing whitespace; then ignoring indentation (re-indented). A block that does not match is sent back with the reason, the most similar lines, and (if it applies) the other file it came from, up to `MODIFICATION_EDIT_RETRIES` times. New files are written in full. Each later file sees earlier files *with* their proposed changes. CRLF, BOM and final newline are preserved. |
| Validate | `change_validator.py` | Never executes code. Syntax (Python `ast`, Tree-sitter for JS/TS), only errors the change introduced; JSON/TOML; new secrets; new undeclared imports (warning); deleted files still imported (error); **Alembic chain**: unknown or reused revision ids, a second head ("set down_revision = '<head>'"). Errors go back to the AI for up to `MAX_CORRECTION_ATTEMPTS` rounds. |
| Diff | `diff_manager.py` | Unified diff per file, +/- counts, flags `delete` and `replace` (≥ 20 lines and > `MODIFICATION_REPLACE_RATIO` of the old lines removed). |

Retrieval algorithm (`retrieve`):
1. Tokenize the prompt and every file: split camelCase/snake_case, drop stop words, strip common
   suffixes, stem to 5-character prefixes (so register/registration/registered match).
2. BM25 over two fields: *structure* (path ×3, symbol names ×2, routes and models ×2, imports ×1;
   weight 1.0) and *content* (weight 0.5).
3. Multiply by a category weight (source > config > tests/docs; generated files ×0.25, old
   migrations ×0.35).
4. Spread 35% of a top-10 file's score to the files it imports and that import it, and add a
   small bonus for entry points.
Each candidate keeps the reasons it matched; they are stored in the modification's `context`.

**Free-tier request sizes** (`request_budget.py`). Free tiers cap the size of one request
(Groq: about 8,000 tokens per minute, so a large planning prompt is always refused) while Gemini
accepts much more. Requests start with `MODIFICATION_CONTEXT_CHARS` of code (edits: half of it;
the repository map at most half of the budget). If every provider failed and at least one said
the request was too large, the same request is rebuilt with half the context, at most twice and
never below 2,000 characters. Quota, outage and auth failures are not retried this way. The file
being edited is always sent whole. Planning asks for at most 3,000 output tokens, edits for
`MODIFICATION_EDIT_OUTPUT_TOKENS`.

**Approval.** `requires` lists what the user must approve explicitly: `approve_deletions`,
`approve_replacements`, `accept_validation_errors`. Without them apply returns 409.

**Apply** (`ModificationService._apply_sync`):
1. Conflict check: each target's current sha1 must equal the proposal's base sha1. Targets must
   have no uncommitted changes.
2. Tag the current HEAD `ai-checkpoint-<id>`.
3. Write the files atomically (inside the project root only).
4. Commit only those paths (`git commit --only`) as "AI App Builder <ai-app-builder@localhost>".
   The user's hooks are disabled (empty `core.hooksPath`) and signing is off. A transient Windows
   "Permission denied" on a git object write (an antivirus lock, seen live) is retried twice.
5. On any failure the original bytes are restored, the paths unstaged, and the proposal goes
   back to `pending` with the error.
6. Re-index the project; report related tests: changed test files and test files importing the
   changed files (not run: Phase 5).

**Revert** checks that the files still hold exactly what was applied, writes back the exact base
bytes (stored base64 in the proposal) and commits "Revert AI modification #N". Nothing is
ever pushed; GitHub clones keep their disabled push URL.

**Recovery.** At startup, modifications left in `drafting` become `failed`. Ones left in
`applying` also become `failed`, with a note pointing to their checkpoint tag.

## Execution engine (`app/services/execution`)

Runs generated or cloned code, its tests and its linter, and feeds failures into AI-assisted
debugging. Repository code is treated as untrusted, so it never runs in the project folder and
never runs without limits.

| Module | Responsibility |
|---|---|
| `project_detector.py` | finds Python and Node components (root + first-level folders); builds logical commands (`{python} {npm} {node} {port} {report}` placeholders), install steps and which kinds need an install first |
| `sandbox.py` | per-project dirs `workspaces/execution/p<id>/{work,reports,logs,host,docker}`; copies the project into `work` before every command (skips `.git`, `node_modules`, venvs, caches, symlinks/junctions; size limits); minimal environments with no secrets |
| `docker_manager.py` | Docker availability (cached), image pull, hardened `docker run` argv, per-project named volumes, kill and cleanup |
| `process_runner.py` | host process runner: Windows Job Object (memory, process count, kill-on-close), POSIX rlimits; timeout/cancel kills the whole tree; live output; head+tail capped capture; capped log file |
| `test_runner.py` | parses results: pytest JUnit XML first, then pytest / node:test (TAP) / mocha / jest / vitest console output; ruff and eslint lint output |
| `error_analyzer.py` | maps traceback and stack paths back to project files, extracts the error type and an excerpt, builds the debug prompt (marked as data, not instructions) |
| `execution_service.py` | validation, backend choice, job orchestration, recording, recovery, debugging and re-run after apply |

**Backends.** `EXECUTION_BACKEND=auto` uses Docker when it is running, otherwise the host runner.

- **Docker:** `--rm --init --network none` (bridge only for an approved install, or to publish a
  run port on `127.0.0.1`), `--memory/--memory-swap/--cpus/--pids-limit`, `--cap-drop ALL`,
  `--security-opt no-new-privileges`, `--read-only` with a `/tmp` tmpfs, `--user 1000:1000`.
  Mounts: the sandbox copy at `/work`, `/reports`, and named volumes for `/cache` (venvs and
  pip/npm caches) and `node_modules`. The Docker socket is never mounted. Named volumes replaced
  bind mounts for these because bind-mount I/O on Windows made an install take 551 s instead of 72 s.
- **Host:** the child starts suspended, is put in a Job Object, then resumed, so it can't escape
  the limits. Environment: PATH plus sandbox-local HOME/TEMP, no API keys or tokens. There is
  **no network or filesystem isolation**, so each request must set `allow_host_execution=true`
  (409 with `requires: "allow_host_execution"` otherwise). `EXECUTION_ALLOW_HOST=false` disables it.

**Flow of one execution.** API validates (project idle, component and command exist, install
approved, arguments safe, port free) → `Execution` row (`queued`) → job on a separate
`LocalJobRunner` (`EXECUTION_MAX_CONCURRENT`, so long test runs don't block AI jobs) → sync the
sandbox → (Docker: pull image, ensure volumes) → install steps or the command → parse results →
analyse failure → record status, exit code, output, `details` (results, analysis, limits,
truncation) → `JobFailed`/`JobCancelled` mirror the outcome in the job. One active execution per
project. Because each execution works on a snapshot copy, applying or reverting a change while
it runs cannot affect it; the next execution picks the change up.

**Installs** need `approve=true`. npm runs with `--ignore-scripts` unless
`allow_install_scripts=true`. The record of what was installed (backend, tools, venv) lives in
`state.json`, so tests and lint know whether pytest/ruff are present.

**AI-assisted debugging.** `POST /debug` with a failed execution id → error analysis → a normal
Modification (`options.origin="debug"`, `execution_id`, `attempt`, `focus_files`; the files named
in the error are ranked first in retrieval) → review in the change preview → apply with
`run_tests=true` re-runs the failing command and links it (`execution.modification_id`,
`modification.execution_status` passed/failed). A chain stops after `MAX_CORRECTION_ATTEMPTS`
(default 3). Nothing is applied without approval.

**Recovery and cleanup.** Executions left `queued`/`running` by a stopped server are marked
failed at startup and leftover containers are removed. Deleting a project removes its execution
directory and Docker volumes.

## Frontend (`frontend/`)

React 19 + Vite, plain CSS, `react-router-dom`, no UI framework. The app is written for end users:
it shows no endpoints, providers' internals or job IDs, and translates errors into plain words
(`friendly()` in `components/ui.jsx`). The browser only ever talks to its own origin (`/api`), so
provider keys never reach it.

- `src/api.js`: fetch wrapper (Bearer token in `sessionStorage`, typed `ApiError`), demo session
  (`ensureSession`), fetch-based SSE reader for job progress (`EventSource` can't send an
  Authorization header), authenticated file download.
- `src/main.jsx`: layout (header, user menu, skip link, footer), routes, toast provider and an
  error boundary.
- `src/pages`: Home (build box, import box, project list with search/filter), Build, Import,
  Project (overview, code, change, test, history; rename/download/delete), Settings (AI
  assistant, usage, account), Login.
- `src/components`: `ui.jsx` (progress steps, notes, diff view, code browser, rich text),
  `Changes.jsx` (change request → review → apply/undo, history), `Testing.jsx` (test runs,
  results, *Fix it with AI*, try-it runs), `feedback.jsx` (toasts, modal, error boundary).
- `src/test`: Vitest + Testing Library with a faked backend (`fakeApi.js`).

### One process, one address (Phase 9)

With `SERVE_FRONTEND=true`, `app/core/frontend.py` serves the built app (`frontend/dist`) from
the API process. It is mounted after all API routers, so it can never shadow an API route:

- `/assets/*` → static files.
- `GET` on any other path → a real file at the top of `dist/` if one exists (path-checked against
  `dist/`), else `index.html` with `Cache-Control: no-cache`, because the app does its own
  routing.
- Paths under `/api`, `/docs`, `/redoc` and `/openapi.json` that match no route stay JSON 404s.

`scripts/start.ps1 -Production` builds the app and starts the backend this way. The `Dockerfile`
and `docker-compose.yml` package the same single process, published on 127.0.0.1 only with no
Docker socket. See `docs/DEPLOYMENT.md` for the path to a hosted deployment (reverse proxy,
secrets, an RQ runner behind the existing `JobRunner` interface, a separate execution host).

## Data model

`users`, `user_ai_preferences`, `projects` (owner FK, unique name per user,
`local_only` flag), `conversations`, `modifications` (plan, diff, approval and
execution status, checkpoint commits), `executions`, `usage_records`, and
`jobs` (UUID ids, progress 0–100, cancellation flag). Enum-like columns use
CHECK constraints. Foreign keys cascade from users and projects; usage rows use
SET NULL so history survives deletion. All timestamps are timezone-aware UTC.
The tables for later phases exist now, so those phases need no schema rework.

Phase 2 (migration `0002`) added `generations` (prompt, options, each stage's
output as JSON, per-file state with sha256 and provider/model, validation
report, correction/run/AI-request counters) and `job_events`, and new project
statuses `needs_input`, `validation_failed`, `cancelled`.

Phase 3 (migration `0003`) added `repositories` (one per GitHub project: owner/name, URL,
protocol, requested/default/selected branch, branch list, visibility, HEAD commit, disk size,
encrypted token, AI consent, analysis and AI summary JSON, last error) and `code_files`
(one row per indexed file: language, category, size, lines, sha1, parse status, symbols,
imports, facts).

Phase 4 (migration `0004`) extended `modifications`: job id, options, stage, retrieval context,
proposal (per file: action, description, base sha1 and bytes, diff, counts, flags, new content
and sha1), validation, warnings, correction/AI-request counters, branch, base/checkpoint/applied/
revert commits, timestamps. Approval statuses are now `drafting`, `pending`, `applying`,
`applied`, `rejected`, `reverted`, `failed`, `cancelled` (the old `approved` maps to `pending`).

Phase 5 (migration `0005`) extended `executions`: owner (`user_id`), `job_id`, `modification_id`
(the AI fix it verifies), `backend` (docker/host), `component`, `details` JSON (parsed results,
error analysis, limits) and `started_at`.
