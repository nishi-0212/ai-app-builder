# Backend test report (Phase 6, 2026-12-21)

Two kinds of test are kept strictly apart:

- **Unit tests (mocked AI).** The AI provider HTTP APIs and the GitHub REST API are replaced by
  fakes that return the providers' real response shapes. Everything else is real: SQLite, files,
  git, processes, Job Objects and the HTTP API (FastAPI `TestClient`). They make no network calls
  and cost nothing.
- **Live integration tests (real services).** They call the real Gemini and Groq free tiers,
  clone real GitHub repositories and run code in real Docker containers. They are marked
  `integration`, are skipped by default, and skip any provider that is not configured.

Environment: Windows 11, Python 3.14.4, Node 24.21, Git 2.54, Docker Desktop 29.5.3 (VM with 4 CPUs
and ~4 GB RAM), Gemini and Groq free-tier keys. Ollama and OpenRouter are not configured.

## 1. Unit tests: 371 tests (last full run 2026-12-22: **371 passed** in 352 s)

Command: `cd backend; .venv\Scripts\python -m pytest`

| File | Tests | Covers |
|---|---|---|
| test_config.py | 5 | settings, `.env` parsing, production requirements |
| test_health_and_db.py | 8 | health endpoints, migrations, commit-before-response |
| test_security_and_users.py | 15 | password hashing, JWT, registration/login, rate limiting, demo session, change password |
| test_providers.py | 33 | Gemini/Groq/OpenRouter/Ollama adapters, error mapping, free-model filtering |
| test_provider_manager.py | 31 | fallback, retries, cooldowns, budgets, local-only, JSON repair, streaming |
| test_ai_api.py | 12 | AI status/models/selection (read and save)/test endpoints, no key leaks |
| test_file_utils.py | 35 | safe paths, junction/symlink escapes, reserved names, size limits |
| test_project_validator.py | 21 | static validation of generated code |
| test_generation_stages.py | 12 | requirements, architecture, file plan, ordering |
| test_generation_pipeline.py | 18 | end-to-end generation API incl. corrections, clarification, resume, cancel, recovery, auto-naming, rename, zip download |
| test_repo_url.py | 62 | URL, branch, token and SSH validation |
| test_code_analysis.py | 22 | Python/JS/TS analyzers, frameworks, routes, models, retrieval |
| test_github_connect.py | 23 | end-to-end connect: public and private, consent, encrypted tokens, errors, isolation |
| test_modification_parts.py | 18 | edit blocks, ranking, plan checks, validator, diffs, request shrinking |
| test_modification_flow.py | 19 | propose/apply/revert, approvals, conflicts, restore on failure, retries, limits |
| test_execution_parts.py | 24 | detection, sandbox copy, no secrets, hardened Docker argv, Job Object limits, parsers, analyzer, loopback binding |
| test_execution_flow.py | 11 | execution API: consent, isolation, timeout/stop, install approval, debug → apply → re-run loop, attempt limit |
| test_serve_frontend.py | 2 | the built app served next to the API; API 404s kept; no reads outside `dist/` |
| **Total** | **371** | |

Frontend: `cd frontend; npm test`: **12 passed** (Vitest + Testing Library, faked backend): demo session, error wording, home list/search/filter/empty state, build options, delete confirmation, test result pass/fail + *Fix it with AI*, change review approvals + apply with tests, AI settings private mode, code in AI text.

Execution unit tests use the **host runner for real**: they start real Python and Node processes
inside Job Objects, and only Docker itself is left out.

During Phase 6 one full run had a single failure: `test_validation_errors_are_corrected` hit the
helper's 30 s job wait while the machine was also running Docker, a browser and two servers. Run
alone, it passed in 13 s. The wait was raised to 90 s; no product code changed.

## 2. Live integration tests (real AI, real GitHub, real Docker)

Command: `.venv\Scripts\python -m pytest -m integration -k <name> -v -s`

| Suite | Tests | Last result | What it proves |
|---|---|---|---|
| `live_providers` | 10 | Gemini and Groq passed (completion, streaming, JSON, full HTTP flow) in Phase 1; Ollama/OpenRouter skipped (not configured) | real free-tier calls, fallback between providers |
| `live_generation` | 1 | passed (Phase 2) | an application generated end to end by real AI |
| `live_github` | 4 | 4 passed, ~41 s (Phase 3) | real clones and analysis of public repositories |
| `live_modification` | 1 | passed, 28 s (Phase 4) | real AI change to expressjs/cors, applied and reverted |
| `live_execution` | 4 | **4 passed, 500 s** (Phase 5) | see below |

`live_execution` details:

| Test | Result |
|---|---|
| Docker: install, test, lint, run, network block | install 72 s; pytest 2 passed (JUnit); ruff found the planted F401; the run printed its output; a DNS lookup inside the container failed, as intended |
| Host runner: install and tests | install 97 s; tests 1.9 s |
| expressjs/cors cloned and tested in Docker | npm install 135 s; **49/49 mocha tests passed** |
| AI debugging (Groq `openai/gpt-oss-120b`) | the planted bug was fixed in 8 AI requests; after apply the failing command was re-run and passed |

Free-tier results vary from day to day. Gemini's per-model daily quotas were exhausted during some
runs; the manager then switched model or provider, which the tests also checked.

## 3. Manual live checks through the running server

Each phase also drove the real HTTP server with the dev database. Details are in PROGRESS.md:
- Phase 2: a to-do CLI was generated (4 files, validation passed).
- Phase 3: four public repositories were connected, plus five failure cases.
- Phase 4: eight modification runs, including the problems they exposed.
- Phase 5: execution smoke tests on both backends.

## 4. Frontend verification (Phase 7)

The POC UI was driven in headless Microsoft Edge (playwright-core) against an isolated backend
(its own temporary database and workspace) and the Vite dev server, with real AI and Docker:

| Flow | Result |
|---|---|
| Register, dashboard, AI provider settings, usage | worked; Gemini and Groq shown available |
| Connect expressjs/cors | cloned and analysed with AI summary |
| Files, Run tab | file tree and code view; Docker runner detected |
| Install (review → approve) and Run tests in Docker | install 102 s; **mocha 49 passed, 0 failed** |
| Modify → change preview → apply → revert | AI diff (+3/−0) shown, applied as a local commit, reverted |
| Generate an app ("mathx" library + pytest) | generation succeeded; tests **5 passed** in Docker |
| Bug injected via Modify, tests re-run | **4 passed, 1 failed** |
| Fix with AI → preview → approve | AI fix applied; failing command re-run automatically: **5 passed, 0 failed** |

UI bugs found and fixed: the repository AI summary was shown as raw JSON, the language list was
empty, and wide code panels overflowed the page. Only console error left: the intended 400 from
"Review install" (install without approval returns the steps to approve).

## 4b. Phase 8/9 verification (2026-12-22)

- Browser walkthrough of every new screen on the production-mode server (one process, port 8010,
  real AI): see PROGRESS.md, Phase 8. No console errors and no 5xx responses. Screenshots:
  `docs/screenshots/12-*` to `26-*`.
- Container: `docker compose` on 127.0.0.1:8020. A real AI build ("Temp Converter", 22 s), then
  install and **6/6 tests** inside the container. See PROGRESS.md, Phase 9.

## 5. What was not tested live

- Ollama (not installed) and OpenRouter (no key): mocked tests only.
- Private GitHub repositories and SSH clones with a registered key: mocked tests only.
- Web servers started with `run` and a published port: the command line, port choice and loopback
  binding are unit-tested, but no live test opens a generated web app in a browser.
