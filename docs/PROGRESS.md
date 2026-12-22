# Development Progress

## Environment (inspected 2026-12-21)

| Item | Found |
|---|---|
| OS | Windows 11 Home 10.0.26300 |
| CPU / RAM | Intel i3-1005G1 (2C/4T) / 7.8 GB |
| Disk (E:) | ~279 GB free |
| Python | 3.14.4 (also uv 0.11.9) |
| Node / npm | 24.21.0 / 11.19.0 |
| Git | 2.54.0 |
| Docker | Desktop 29.5.3; daemon started in Phase 5 (VM: 4 CPUs, ~4 GB) |
| Redis | not installed |
| Ollama | not installed |
| AI API keys | Gemini and Groq added during Phase 1 |

Implications: local inference is limited to small models (~1.5–3B) on this
hardware. Docker Desktop must be started before Phase 5. RQ needs `fork`, so on
Windows the Phase 8 worker must use RQ's `SimpleWorker` or the planned local
fallback worker.

## Phase 1 — Backend Foundation: ✅ complete (approved 2026-12-21)

Done:
- Project structure and FastAPI app factory
- Environment-based configuration
- SQLite with all models and an Alembic migration
- Health APIs (`/api/health`, `/api/health/system`)
- User registration, login and JWT auth (needed to protect model selection and usage)
- AI provider abstraction with four providers
- Provider manager: priority, fallback, retries, backoff, rate limits, cooldowns,
  budgets, local-only routing, usage and token tracking, JSON output with a
  repair loop, and SSE streaming
- Model discovery (free models only), per-user model selection, AI test endpoints
- Setup and start scripts, plus the documents in `docs/`

Test results: 89 unit tests pass, with mocked providers. All 10 live integration
tests skipped because no keys are configured and Ollama isn't installed.
Separately, a manual probe without keys checked the real OpenRouter model list
(15 free models parsed) and the real Gemini, Groq and OpenRouter auth-error
responses. That probe found that Gemini signals an invalid key with HTTP 400; this is fixed and has a test.

### Live integration run (2026-12-21, Gemini + Groq keys added)

| Test | Result |
|---|---|
| Gemini: models + completion | PASS (`gemini-3.8-flash` → "pong", 55.6 s) |
| Gemini: streaming | PASS ("pong") |
| Structured JSON (Gemini) | PASS (`gemini-3.6-flash` → language=Python, year=1991, 1st attempt) |
| Full HTTP API flow | PASS (`gemini-3.6-flash` → "pong", usage recorded) |
| Groq: completion / streaming | FAIL: Groq answers 401 `expired_api_key`; the key needs replacing |
| Ollama, OpenRouter | skipped (not installed / not configured) |

Problems the live runs exposed, now fixed (98 unit tests pass):
1. Gemini's newest models returned 503 "high demand" and one timed out after
   90 s. The manager kept retrying the same model and then gave up on Gemini.
   It now switches to the next free model of the same provider
   (`AI_MAX_MODELS_PER_PROVIDER`, default 3). A timeout or 503 never retries
   the same model. A model the user pinned is never swapped.
2. Gemini's free tier quota is per model (for example 20 requests/day on
   `gemini-3.8-flash`). One exhausted model had cooled down all of Gemini.
   Rate-limit and quota cooldowns are now per model for Gemini and Groq, and
   provider-wide for OpenRouter, whose free limit covers the whole account.
   `/api/ai/status` shows `models_cooling_down`.
3. Provider error codes are now included in messages, for example
   `Invalid API Key (expired_api_key)`.
4. Gemini's output tokens were `None` for thinking models; they now count
   thought tokens.

### Live integration run 3 (2026-12-21, new Groq key)

| Test | Result |
|---|---|
| Groq: models + completion | PASS (`openai/gpt-oss-120b` → "pong", 585 ms, 78 in / 50 out tokens) |
| Groq: streaming | PASS ("pong") |
| Full HTTP API flow | PASS (Gemini failed → fell back to Groq → "pong") |
| Gemini: completion, streaming, structured JSON | FAIL: Gemini free tier unavailable at run time (see below) |

Gemini state at run time: `gemini-3.8-flash` and `gemini-3.7-flash` had used up
their 20 requests/day, and `gemini-3.6-flash` and `gemini-3.5-flash` returned
503 "high demand". `gemini-2.5-flash` is still listed by `/models` but returns
404 "no longer available to new users". The manager did the right thing each
time: it cooled down exhausted models per model, switched models on 503, and
stopped at 3 models. Gemini had passed all its live tests in run 2 earlier the same day.

Fix from this run: a model that is listed but can't be served (404) is now
parked for `AI_QUOTA_COOLDOWN_SECONDS` instead of being rediscovered and
retried (99 unit tests pass).

Known limitation: cooldowns live in memory, so after a restart each exhausted
model costs one fast 429 before it is parked again.

## Phase 2 — Application Generation Engine: ✅ complete (approved 2026-12-21)

Started 2026-12-21 after approval. Implemented:
- Prompt processing and validation (`prompt_analyzer`)
- Requirement analysis with clarification questions; "ask" pauses for essential questions, "assume" uses defaults
- Architecture generation (stack, modules, database schema, API endpoints, dependencies, run/test commands)
- File planning with dependency-first ordering (topological sort, cycle breaking)
- Code generation one file per AI request, with dependency contents as context
- Safe file creation (path-traversal, junction/symlink, reserved-name, executable-type and size protection)
- Static validation (syntax, imports, declared dependencies, HTML/CSS/JSON, dependency sources, secrets, test detection)
- Bounded AI correction rounds (`MAX_CORRECTION_ATTEMPTS`, default 3)
- Resume after failure/cancellation without repeating completed stages
- Background jobs: SQLite job store + in-process runner (global concurrency limit, cancellation,
  progress log, SSE stream, restart recovery)
- APIs: generate, clarify, retry, generation record, projects list/detail/delete, file browser,
  conversations, jobs list/status/logs/events/cancel
- Usage limits enforced: projects per user, generations per day (counts generation runs)
- Provider manager improvement: overloaded/timed-out models get a 60 s cooldown (found in the live run)

Tests: 184 unit tests pass (mocked AI). New: file safety (incl. a real directory-junction escape),
validator, stage logic, and 17 end-to-end API pipeline tests (success, corrections, bounded
corrections, dependency fix, clarification, assume mode, failure + resume, unsafe AI paths,
rejection, prompt validation, limits, isolation, delete confirmation, cancellation, restart recovery).

### Live generation run (2026-12-21, real AI, real server, dev database)
Prompt: Python CLI to-do manager (add/list/done/delete, JSON storage, pytest tests).
- Result: **succeeded in 54 s**, 4 files, validation **passed**, 0 corrections.
- Requirements/architecture/file plan: Groq `openai/gpt-oss-120b`; code: Groq (requirements.txt)
  and Gemini `gemini-3.1-flash-lite` (the other models were quota-exhausted or overloaded).
- 23 provider requests in total, 7 successful; the 16 failures were instant quota/overload replies,
  which is what led to the overload-cooldown fix.
- Manual check (by the developer, on a scratch copy, after reading the code): the generated
  app's 8 pytest tests pass and its CLI works. The platform itself never ran the code.
- Output: `workspaces/generated_projects/u1/1-todo-cli-demo/` (owner: demo@example.com).

Known limitations:
- Generated tests are detected, not executed (Phase 5 sandbox).
- ~~JSX/TypeScript syntax is not parsed yet~~ resolved in Phase 3 (Tree-sitter).
- Jobs run in the API process; Redis/RQ runner not implemented (Redis not installed, RQ needs fork).
- Cooldowns are in memory (reset on restart).
- `ai_requests` counts every provider attempt including fast failures.

## Phase 3 — GitHub Integration & Codebase Understanding: ✅ complete (approved 2026-12-21)

Started 2026-12-21 after approval. Implemented:
- Repository URL validation (https, SSH, `/tree/<branch>`), branch-name and token validation
- Access check through the GitHub REST API (visibility, default branch, size), with clear errors
- Branch detection (`git ls-remote --symref`), branch selection with fallback, shallow single-branch clone
- Hardened git execution: token as a header via environment config (never on disk or in logs),
  pinned SSH host keys, no submodules/LFS/symlinks/file protocol, timeouts, cancel, size watch,
  process-tree kill, push disabled on every clone
- Optional encrypted token storage (Fernet; key from `CREDENTIAL_ENCRYPTION_KEY`, generated in dev)
- Privacy: private repositories are local-AI only unless the user consents
- Codebase understanding: recursive scan with ignore rules, file classification, language and
  framework detection (with evidence), dependency files, functions/classes/components/methods,
  imports, internal import graph and core files, entry points with reasons, config files,
  API routes (FastAPI, Flask, Django, Express, NestJS), database models (SQLAlchemy, SQLModel,
  Django, Flask-SQLAlchemy, MongoEngine, Mongoose, Sequelize, TypeORM, Prisma), syntax errors
- Per-file code index stored in `code_files` (ready for Phase 4 context retrieval)
- Optional AI narrative summary built from the analysis (source code is not sent)
- APIs: `POST /api/github/connect`, `GET /api/github/{id}/status|structure|summary|file`,
  `POST /api/github/{id}/reanalyze`, `DELETE /api/github/{id}/token`
- Generation validator now parses JSX/TS/TSX with Tree-sitter

Bugs found by live testing and fixed (each has a regression test):
1. **Request commits ran after the response** (since Phase 1): FastAPI 0.168 runs the code after
   a dependency's `yield` once the response is sent. So `DELETE` answered 204 before the deletion
   was saved, and the next request still saw the project. Now the session commits before the response.
2. **Clone failed with "Permission denied" on the pack file**: the size watcher used `os.lstat`,
   which opens files on Windows and blocked git's rename. It now uses `scandir` and opens no files.
3. **SSH always failed host-key verification**: the project path has a space ("New folder (2)"), and
   ssh split the known_hosts path. It is now quoted for both the shell and ssh.
4. **Project deletion failed (file in use)**: GitPython `Repo` objects were not closed, and their helper
   processes locked pack files. All are closed now.
5. Analysis quality: routes, models and entry points from **test files** were reported as the app's API.
   SQLModel tables inheriting through a base class were missed.

Tests (mocked GitHub API and AI; real git against a local fixture repository):
**293 unit tests pass.** New this phase: URL, branch, token and SSH-quoting validation (62); code
analysis (22); 23 end-to-end connect tests covering:
- public connect with the status/structure/summary/file endpoints and push disabled
- AI narrative with the README treated as data, and AI failure tolerance
- a private repo without consent staying local-only (only Ollama called); with consent it may use the cloud
- saved tokens encrypted and absent from the DB file, `.git` and API output; token deletion
- branch selection, a missing branch, an oversized repo, an inaccessible repo, a GitHub API outage
- 7 invalid inputs, reanalyze, remote check, user isolation, delete

Plus the commit-before-response regression test (in `test_health_and_db.py`).

### Live run (2026-12-21, real GitHub, real server, dev database)
| Repository | Result | Time | Findings |
|---|---|---|---|
| octocat/Hello-World | ✅ ready | 28 s | 3 branches, default `master`, 1 file; AI summary by Groq |
| pallets/itsdangerous | ✅ ready | 19–24 s | Python, pyproject, pytest; core files `exc.py`, `encoding.py`, `serializer.py`; AI summary by Groq (first attempt failed: bug 2, fixed) |
| expressjs/cors | ✅ ready | 18 s | JavaScript, Express, Mocha; entry `lib/index.js`; 7 branches (routes in tests now excluded: bug 5) |
| fastapi/full-stack-fastapi-template | ✅ ready | 32 s | 251 files, 14,198 LOC; 15 frameworks (FastAPI, React, SQLModel, Vite, Playwright…); 23 routes; models `User`, `Item` (after fix 5); entries `backend/app/main.py`, `frontend/src/main.tsx`; AI summary by Gemini |
| non-existent repository | ✅ fails clearly | — | "was not found. If it is private, provide a personal access token" |
| missing branch | ✅ fails clearly | — | "Available branches: master, octocat-patch-1, test"; nothing left on disk |
| SSH URL (no key on this machine) | ✅ fails clearly | — | "no SSH key on this machine is authorised… use the https URL with a token" (host key verified, after fix 3) |
| credentials in URL | ✅ HTTP 400 | — | rejected before any network call |

Also verified live:
- the remote check reports `up_to_date`
- reanalyze works
- deleting projects removes their clones
- server logs have no errors and contain no configured secret

Repeatable live test: `pytest -m integration -k live_github` (4 tests, all pass, ~41 s).

Known limitations:
- SSH needs the user's own key registered on GitHub. Private-repository access was tested
  with mocks only, because no private repository or token was available.
- Shallow clone (last 50 commits; `GITHUB_CLONE_DEPTH=0` for full history). Only the chosen branch is fetched.
- Unauthenticated GitHub API: 60 requests/hour; when it is exhausted, connect continues using git only.
- Symbols, routes and models are extracted for Python, JS/TS/JSX/TSX and Prisma. Other languages are
  counted and classified only.
- Route and model detection is pattern-based. Dynamic registration (loops, factories) is not seen.
- Development stores the token-encryption key in `backend/data/.credential_key`. Production requires the env var.
- Context retrieval for modification is Phase 4.

## Phase 4 — Code Modification Engine: ✅ complete (approved 2026-12-21)

Started 2026-12-21 after approval. Implemented (details in ARCHITECTURE.md):
- Context retrieval: BM25 over file structure and content, category weights, import-graph
  spreading, entry-point prior; each candidate file records why it matched
- Modification planning with the AI (JSON plan; one optional round to read more files), checked
  against the real repository before anything is generated
- File-level changes as SEARCH/REPLACE edit blocks (minimal, targeted; never a regenerated
  file); bounded retries with precise feedback; new files written in full
- Validation without executing code, incl. a check that new Alembic migrations extend the
  current head; up to 3 AI correction rounds
- Unified diffs, change summary, deletion/replacement flags
- Approval workflow: pending → apply / reject; deletions, large rewrites and unresolved
  validation errors need explicit approval flags
- Apply: conflict and uncommitted-change checks, checkpoint tag, one local commit of only the
  proposed files, full restore on failure
- Rollback: exact-byte revert as a new commit; local history and per-commit diffs
- Automatic shrinking of AI requests that free tiers refuse as too large
- Related tests identified after apply (not run: Phase 5)
- Migration `0004`; APIs: `POST /api/projects/{id}/modify`, `GET /api/projects/{id}/changes[/{mid}[/diff]]`,
  `POST /api/projects/{id}/changes/apply|reject|revert`, `GET /api/projects/{id}/history[/{commit}/diff]`

Problems found by live testing and fixed (each has a regression test):
1. **Edits aimed at the wrong file** (todo app, attempts 1–2): while editing the test file, the AI
   copied SEARCH text from the module it had just changed. Fixes: the retry names the file the text
   came from and shows the closest real lines; related files are shown *with* their proposed
   changes; the prompt states which file is the only one to edit. Attempt 3 succeeded.
2. **Second Alembic head** (template, mod 4): the AI chained the new migration onto an old revision.
   The validator now reports it with the correct parent; in the next live run, one correction round
   fixed it.
3. **"All AI providers failed" without reasons**: the error now lists each provider/model and why.
4. **Free-tier request size** (template, mods 5–6): Groq refuses any request over about 8,000 tokens
   ("Request too large … Limit 8000, Requested 16558"), and Gemini's daily quota was used up. So
   planning a 251-file repository always failed. Fixes: a smaller default context (40k → 24k
   characters), a repository map capped by size, plan output 6,000 → 3,000 tokens, edit output
   12,000 → 4,000 tokens, and an automatic retry with half the context (at most twice) when a
   provider says the request is too large.
5. **Commit failed with "Permission denied" on a git object** (template, first apply): a transient
   Windows lock (most likely antivirus). Every file was restored correctly, and a second apply
   worked. Commits now retry twice after a short pause.
6. **No related tests found for cors**: its tests `require('..')`, which Node resolves through
   `package.json` `main`, and the folder is `test/`, not `tests/`. Both are recognised now.
7. `tests.identified` mixed file paths with the AI's prose; it is now split into `identified` and `suggested`.

Tests (mocked AI; real git, real files): **330 unit tests pass.** 37 are new this phase:
- **18 on the building blocks:** edit-block parsing and matching, closest-match hints,
  CRLF/BOM, tokenizer and ranking, repository map, plan checks, validator incl. Alembic, diffs
  and flags, request shrinking, package-main resolution.
- **19 end-to-end:**
  - propose/apply/history/revert; reject; approvals
  - conflicts on apply and revert; an uncommitted target blocks apply
  - a failed apply restores every file; a transient git error is retried
  - edit retries with feedback; later files see earlier changes
  - unusable edits fail; validation is corrected, or needs acceptance
  - non-code or bad plans fail; the planner reads more files once
  - CRLF+BOM preserved
  - an AI outage fails with reasons; local-only projects use only Ollama
  - limits, isolation and busy projects; recovery after a restart

### Live runs (2026-12-21, real AI, real server, dev database)
| # | Project | Request | Result |
|---|---|---|---|
| 1–2 | todo app (generated) | add a `clear` command | ❌ failed cleanly: edits copied from the wrong file (problem 1); nothing changed |
| 3 | todo app | same | ✅ 1 file, +17/−0, Groq, 8 AI requests, 12 s; applied (commit `b247341`). Checked by hand in a scratch copy: 8 existing tests pass, `clear` removes only done tasks |
| 4 | FastAPI template (GitHub) | integer priority field | ⚠️ 3 files; migration on the wrong parent (problem 2): rejected |
| 5–6 | FastAPI template | same | ❌ failed cleanly: Gemini quota used up, Groq "request too large" (problem 4) |
| 7 | FastAPI template | priority low/medium/high | ✅ after the fix: planning request shrunk once and planned by Groq; edits by Gemini; Alembic parent corrected in 1 round; 2 files +31/−0; 15 AI requests, 29 s. Applied (local commit `e7b5a02`, tag `ai-checkpoint-7`, branch 1 ahead of origin, `git push` impossible), then reverted: tree identical to the original commit |
| 8 | expressjs/cors (GitHub, JS) | TypeError on negative `maxAge` | ✅ 1 file +3/−0, Groq, 9 AI requests, 17 s; applied and reverted |

Repeatable live test: `pytest -m integration -k live_modification`. It clones cors, then
proposes, applies and reverts with real AI. It passed in 28 s.

Quality notes from the live runs (not fixed automatically):
- Mod 7 stored priority as free text; the requested values (low/medium/high) were not enforced.
- Mod 8 added semicolons in a codebase that does not use them.
- The AI follows the visible patterns, but small style details still need human review, which
  is what the approval step is for.

Known limitations:
- Tests are identified but not executed: running repository code needs the isolated environment
  (Phase 5).
- Validation is static (syntax, imports, secrets, Alembic chain); it cannot prove behaviour.
- Edits need UTF-8 text files of at most `ANALYSIS_MAX_FILE_BYTES`; binary files can only be deleted.
- Free tiers bound quality: with large repositories the request may be shrunk, and the AI then sees
  fewer files in full (always the best-ranked first). Gemini daily quotas can run out after a few
  modifications.
- One modification runs per project at a time; at most 12 files per modification.
- Revert needs the files to be unchanged since apply (otherwise 409, listing the files).

## Phase 5 — Execution and Testing: ✅ complete (2026-12-21)

The user asked for Phases 5–7 to be completed without a gate after each phase.

Implemented (details in ARCHITECTURE.md):
- Project detection: Python and Node components (root + first-level folders), run, test and lint
  commands, install steps
- Two execution backends:
  - **Docker** (hardened: no network except for approved installs, read-only root, non-root
    user, all capabilities dropped, memory/CPU/process limits, no Docker socket);
  - **restricted host runner** (Windows Job Object with memory and process limits, whole-tree
    kill, minimal environment without secrets). It needs explicit consent per request.
- Sandbox copy for every command; the project folder is never written by executed code
- Dependency installation only with explicit approval; npm install scripts off by default
- Process management: queue, one execution per project, timeouts, stop/cancel, restart recovery,
  leftover-container cleanup, sandbox and volume cleanup when a project is deleted
- Capture of stdout, stderr and exit code; live progress through the job stream; capped output and
  log files
- Test results: pytest (JUnit XML), node:test/TAP, mocha, jest, vitest; lint: ruff, eslint
- Error analysis: traceback/stack paths mapped to project files, error type, excerpt
- AI-assisted debugging: failure → analysis → a normal modification proposal (files named in the
  error ranked first) → approval → apply → re-run of the failing command → passed/failed recorded.
  At most `MAX_CORRECTION_ATTEMPTS` (3) per chain.
- Apply with `run_tests=true` runs the project's tests after any modification
- Migration `0005`; APIs: `GET /environment`, `POST /install`, `/run`, `/test`, `/debug`,
  `GET /status`, `/logs`, `/executions/{eid}[/log]`, `POST /executions/{eid}/stop`

Problems found while testing, and fixed:
1. Children started at below-normal priority starved while Docker booted, so commands timed out
   with no output. The priority limit was removed.
2. A Docker install took **551 s** because of bind-mount I/O on Windows. Venvs, caches and
   `node_modules` moved to per-project named volumes, and the install now takes **72 s**.
3. Detection on real projects:
   - the todo CLI had no entry point (any root-level `__main__` script now counts);
   - itsdangerous's test dependencies were in a dependency group (now installed);
   - the FastAPI template got a bogus root Python component.
4. `AssertionError [ERR_ASSERTION]` from node:test was not recognised. TAP output is now parsed too.
5. ruff reported `EXE002` for every file on bind mounts, because of the exec bit. That rule is now
   ignored.
6. Found in Phase 6: uvicorn and Flask servers were started with `--host 0.0.0.0` on the host
   runner too, so a generated app would have been reachable from the local network. They now
   bind `127.0.0.1` on the host (the `HOST` env is set too) and `0.0.0.0` only inside Docker, where
   the port is published on `127.0.0.1`. A regression test was added.

Tests (mocked AI; real processes, real files): 35 new unit tests.
- **24 on the parts:** detection, sandbox copy incl. a junction, no secrets in the environment,
  hardened Docker command line, process output/exit code/log, tree kill on timeout, cancel,
  memory and process limits, output cap, missing program, parsers, analyzer, debug prompt,
  loopback bind on the host.
- **11 end-to-end through the API:** consent, run output and sandbox isolation, failure analysis,
  timeout/stop/one-at-a-time, cancel via the jobs API, install approval and the install rule, user
  isolation, host runner disabled, delete removes the sandbox, the full debug → apply → re-run
  loop, the attempt limit.

### Live runs (2026-12-21, real Docker, real AI)
`pytest -m integration -k live_execution`: **4 passed in 500 s.**

| Test | Result |
|---|---|
| Docker, Python project | install 72 s; tests 2 passed (JUnit); lint found the planted F401; run printed the result; a network probe in the container failed to resolve DNS, as intended |
| Host runner, same project | install 97 s; tests 1.9 s; lint 28 s |
| expressjs/cors cloned, tested in Docker | npm install 135 s; **49/49 tests passed** |
| AI debugging (Groq `openai/gpt-oss-120b`) | a planted bug in a Node project; the AI fixed `discount()` (8 AI requests); after apply, the re-run passed |

Also smoke-tested through the HTTP API on both backends with the dev projects (todo CLI, cors,
itsdangerous, FastAPI template detection).

## Phase 8 — Market-ready frontend: ✅ complete (2026-12-22)
Authorized by the user on 2026-12-22 ("continue building the complete app … dont wait for my
approvals"). This builds on the plain-language UI the user asked for on 2026-12-21: no backend
details on screen, and no sign-in in local demo mode.

**Built**
- Accounts: a sign-in / create-account page (used when demo mode is off), a user menu, sign out,
  and change password (`POST /api/users/me/password`).
- Settings:
  - *AI assistant*: Automatic or one free service and model, and *Keep everything on this
    computer* (`PUT /api/ai/selection`), plus *Say hello to the AI*.
  - *Usage*: requests today, per service.
  - *Account*.
- Projects:
  - Search and an All / Built / Imported filter; loading skeletons and empty states.
  - Rename (`PATCH /api/projects/{id}`).
  - Download as zip (`GET /api/projects/{id}/download`; skips git history, installed packages
    and caches; 200 MB cap).
  - Delete, after typing the name to confirm.
- Building: *More options* (name, *Ask me questions first*, private on-device AI). When no name
  is given, the project is named after the app the AI designed (unique per user).
- Importing: options for the branch, a token (+ save), consent before cloud AI, and on-device
  only.
- Quality: toasts, an error boundary, a page-not-found page, focus styles, a skip link, a phone
  layout (below 720 px), and AI text with `code` shown as code (never as HTML).
- Frontend tests: Vitest + Testing Library, with a faked backend (`src/test/fakeApi.js`):
  **12 passed**.

**Verified in a browser** (2026-12-22, production mode on port 8010, real AI, isolated data
folder):
- Empty home → build with options → the AI named the app "Tip Splitter" → renamed it → download
  gave `Bill-Splitter.zip` (2.4 KB) → search and filter.
- User menu → AI settings, private toggle, usage, account.
- Page not found, phone layout, delete (stays disabled until the name is typed).
- Sign-in page with demo mode off → create an account → change password → sign out.
- No console errors and no 5xx responses. Screenshots: `docs/screenshots/12-*` to `26-*`.

### Visual redesign (2026-12-22, at the user's request: "make it market ready with modern UI, visuals, user interactive UI")
- **Design system:** a new set of styles with light and dark themes, a glass header, an
  animated aurora background, gradient buttons, and motion that respects reduced-motion
  settings.
- **New interactive pieces** (`components/fx.jsx`):
  - theme switch;
  - Ctrl+K command palette;
  - typing headline;
  - counting stats;
  - results ring;
  - confetti on a finished build or when all tests pass;
  - per-project cover art.
- **Upgraded screens:**
  - live progress: orb, timer, percentage, connected steps, tips;
  - project banner and pill tabs;
  - toasts with a countdown bar;
  - animated sign-in page;
  - a 404 page.
- **Checks:** frontend tests 12 passed and the build is clean. A browser walkthrough on an isolated
  server (port 8011, real AI) covered light, dark, quick search and phone layouts, with no
  console errors and no 5xx responses. Screenshots: `docs/screenshots/27-*` to `34-*`.

### Redesign v2 and v3 (2026-12-22, at the user's request)
- **v2, "like linear.app":** a sidebar layout, line icons, list rows for projects, dark first,
  quieter motion. Confetti, the typing headline and the aurora background were removed.
- **v3, "a home page first, no blue/violet, signature colours, new logo":**
  - new introduction page at `/` (`pages/Landing.jsx`); the app moved to `/app`;
  - palette: Spruce `#1F6F5C` and Clay `#C8603F` (bold pair) and Brass `#E3B04B` (accent);
    graphite and ivory surfaces; serif italic emphasis;
  - new block logo (`Mark` in `components/icons.jsx`) and favicon;
  - pop-ups render above the page (portal), fixing a clipping bug.
- **Checks:** frontend tests 12 passed, build clean, no leftover blue or violet colours in the
  code. Browser walkthrough on an isolated server (port 8011): landing page (dark, light,
  phone), app home, and a test run, with no console errors and no 5xx responses.
  Screenshots: `docs/screenshots/35-*` to `41-*` (27–34 show the older look).

### Palette v4 and a "Fix it with AI" bug fix (2026-12-22)
- **Palette**, from the user's swatch: Ink `#0D1B2A`, Navy `#1B263B`, Slate `#415A77`, Sage `#778D7A`,
  Sand `#D4C4A8`, Cream `#F4F1DE`. The CSS variable names kept their roles (`--spruce` = Slate,
  `--clay` = Sage, `--brass` = accent: Sand in the dark theme, Navy in the light theme). The logo and
  favicon were recoloured. Screenshots checked in both themes.
- **Bug (seen live on project 7):** the AI-built app's tests could not load because FastAPI's test client
  needs `httpx2`/`httpx`, which `requirements.txt` did not declare. "Fix it with AI" then failed before
  asking the AI: git could not write one object file ("Permission denied"), a short-lived lock on
  E: (a different file each attempt; the same steps worked on a copy).
  - The first history checkpoint now retries brief git write errors, as commits already did
    (3 retries: 0.5 s, 1.5 s, 3 s).
  - The install record keeps a fingerprint of the dependency files; if they change (for example a fix
    adds a package), the project counts as not installed and is set up again before the next run.
  - The fix instructions tell the AI that a missing package belongs in the dependency file.
  - The generator's checks flag `fastapi.testclient` / `starlette.testclient` without `httpx2`/`httpx`.
  - Tests: 3 new; backend 374 passed, frontend 12 passed.

### Palette v5, interactive layer, and the "fix loop" (2026-12-22)
- **Fix loop (seen live on project 7):** each AI fix (adding `httpx2`, then `httpx`) was applied, but the
  re-check reused the packages installed before the fix, so the tests failed the same way every time.
  - Install records made before fingerprints existed now count as out of date when a dependency file
    changed after the install.
  - "Apply the fix and re-check" now sets the project up again first when its dependencies are missing
    or out of date (an install execution marked `then: tests_after_apply`), then starts the check by
    itself; the job result carries `next_job_id` and the review screen follows it.
  - Verified on project 7 in the real app: Run tests reinstalled, the tests now load and run
    (3 of 7 pass; the 4 failures are a real bug in the generated `auth.py`, which "Fix it with AI" can
    now work on). Tests: 1 new and 1 updated; backend 375 passed, frontend 12 passed.
- **Palette:** Hellblau `#A0BEDA` + Schokobraun `#34211B`, accent Coral `#F27652`. New logo: a loop with
  a spark.
- **Interactive layer** (`components/motion.jsx`): cursor-reactive dot field, cursor spotlight on cards,
  click ripples, sliding indicators, pass burst, resizable sidebar. All of it is off with reduced motion.

### "Try your app" on the Overview, and npm on Render (2026-12-22, at the user's request)
- Render fix: Node projects failed with "Node.js/npm is not installed". Debian puts npm at
  `/usr/share/nodejs/npm/bin/npm-cli.js`, so `host_node()` now also follows the `npm` command to its real file.
  This was checked inside the image (npm 9.2.0), and the Node install/test/fix flow passed there.
- New: the Overview of a built app has a *Try your app* card, so you can explore the app before testing or
  changing it. Backend: `GET /api/projects/{id}/preview`, `POST /run` with `preview=true`, `preview_url` in
  `/status`, and the `/preview/<token>/...` route (`app/api/preview.py`, `app/services/execution/preview.py`).
- Tests: `tests/unit/test_preview.py` (8) covers:
  - a static site;
  - hidden and outside files, plus forged, expired and other-user links;
  - a real Node web app through the proxy: page, JSON, POST, redirect, no cookies or sign-in forwarded;
  - Vite detection;
  - CORS preflight.
- Browser check on an isolated server (port 8011):
  - static site: RSVP clicked twice gave "2 guests coming" (storage works in the sandbox);
  - Node notes app: started, a note was added through its own API, then Stop closed the frame;
  - command-line app: printed "Your list: milk eggs".
- Backend unit suite: **385 passed**. Frontend: 12 passed. `vite build`: OK.

## Phase 9 — Deployment readiness: ✅ complete (2026-12-22); nothing deployed
The spec forbids public deployment, so Phase 9 makes the app *ready* to deploy without changing
the backend architecture, and deploys nothing.

- `SERVE_FRONTEND=true` (`app/core/frontend.py`): the backend serves the built app with routing
  fallback, so one process serves one address. Unknown API paths stay 404; reading outside
  `dist/` is blocked. Tests: `tests/unit/test_serve_frontend.py`.
- `scripts/start.ps1 -Production`: builds the app, then starts the backend serving it.
- `Dockerfile` (two stages, unprivileged user, health check), `.dockerignore` (no `.env` or
  data in the image), and `docker-compose.yml`:
  - published on `127.0.0.1` only;
  - data kept in a volume;
  - no Docker socket mounted;
  - `no-new-privileges`.
- `docs/DEPLOYMENT.md`: the three run modes, the production settings, what a hosted deployment
  would add (HTTPS proxy, secrets, an RQ worker behind the existing `JobRunner` interface, a
  separate execution host, backups), and a checklist.

**Verified 2026-12-22**
- `start.ps1 -Production -Port 8010` was run for real: all checks passed, the app was built, Gemini and Groq
  were available, and the app was served on :8010 (then stopped by its PID). Routes checked on port 8010: `/`, `/projects/5` and
  `/settings/usage` return the app; `/assets/*` the files; `/api/nope` gives a JSON 404; `/docs`
  works. The browser walkthrough above ran on it.
- `docker build` succeeded. `docker compose -p aiab-check up` on port 8020 gave a healthy
  container, published as `127.0.0.1:8020->8000` only, running as uid 10001. Then:
  - demo session → 404 (off in the container);
  - an account was registered;
  - Gemini and Groq were reachable from the container;
  - a **real AI build** gave "Temp Converter" in 22 s;
  - install, then **6/6 tests passed** with the runner inside the container.
  The check container and its volume were removed afterwards; the image `ai-app-builder:local`
  is kept.
- Backend unit suite: **371 passed** (352 s). Frontend: **12 passed**. `vite build`: OK.

## Next phases
- [x] Phase 2 — Application generation engine
- [x] Phase 3 — GitHub integration
- [x] Phase 4 — Code modification engine
- [x] Phase 5 — Execution and testing
- [x] Phase 6 — Backend validation and documentation (BACKEND_TEST_REPORT.md, API.md, ARCHITECTURE.md, KNOWN_LIMITATIONS.md, README)
- [x] Phase 7 — POC frontend (React + Vite, all 13 screens; verified in a browser, see BACKEND_TEST_REPORT.md §4)
- [x] Phase 8 — Market-ready frontend (authorized 2026-12-22)
- [x] Phase 9 — Deployment readiness (local only; nothing deployed, as the spec requires)
