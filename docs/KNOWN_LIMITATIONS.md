# Known limitations (as of Phase 9)

This lists what the platform does **not** do, or does only partly. Each item was found while
building or testing; none is hidden behind a fake success response.

## Scope

- Deployment-ready, not deployed (Phase 9, by the spec's rules). Every way of running the app
  (development, `start.ps1 -Production`, `docker compose`) is reachable only at `127.0.0.1`.
  `docs/DEPLOYMENT.md` lists what a hosted deployment would still need: HTTPS proxy, secrets,
  a worker split, an execution host, and backups.
- Single machine, single process: the API, the job worker and the execution runner share one
  Python process. Redis/RQ is not used: Redis is not installed here and RQ's default worker needs
  `os.fork`, which Windows doesn't have. The `JobRunner` interface allows adding it later.

## AI providers (free tiers)

- Output quality and speed depend on free-tier models and their quotas. Gemini's daily free quota
  can run out after a few generations or modifications; requests then fall back to Groq or
  OpenRouter `:free` models, or fail with a clear error. A paid model is used only if a
  Together API key is set (see the README).
- Ollama (local inference) is supported but was **not tested live**, because it isn't installed on
  this machine. Its adapter is covered by mocked tests only.
- Provider cooldowns are kept in memory. After a restart, each exhausted model costs one fast 429
  before it is parked again.
- `ai_requests` counters include every provider attempt, fast failures included.

## Application generation

- Generated code is checked statically (syntax, imports, declared dependencies, secrets). It
  doesn't prove the app works. Use the execution API to install, run and test it.
- Large applications are limited by free-tier request sizes and `MAX_GENERATED_FILES`.

## GitHub

- SSH needs the user's own key registered on GitHub. Private-repository access was tested with
  mocks only, because no private repository or token was available.
- Shallow clone (last 50 commits by default) of the chosen branch only.
- The unauthenticated GitHub API allows 60 requests per hour. When it is exhausted, connecting
  continues with git alone.
- Symbol, route and model extraction covers Python, JS/TS/JSX/TSX and Prisma, and is
  pattern-based. Routes registered dynamically are not seen.
- In development the token-encryption key is stored in `backend/data/.credential_key`. Production
  requires it as an environment variable.
- The platform never pushes. Applied changes are local commits only; pushing is left to the user.

## Code modification

- Validation is static and cannot prove behaviour. Apply with `run_tests=true` to run the tests.
- Only UTF-8 text files up to `ANALYSIS_MAX_FILE_BYTES` can be edited; binary files can only be
  deleted.
- With large repositories the AI request is shrunk to fit free-tier limits, so the AI sees fewer
  files in full (always the best-ranked first).
- One modification per project at a time, and at most 12 files per modification.
- Revert needs the files to be unchanged since apply; otherwise it returns 409 listing the files.

## Execution and testing

- **Host backend isolation is partial.** Without Docker, code runs as a normal Windows process
  inside a Job Object (memory and process-count limits, the whole tree is killed on timeout), with a
  minimal environment that contains no secrets, in a sandbox copy. It still has the user's network
  access and file permissions, which is why every host request needs `allow_host_execution=true`
  (and why `EXECUTION_ALLOW_HOST=false` exists). Docker is the safe default when it is running.
- Docker on Windows is slow on small machines. On this 4-CPU / ~4 GB Docker VM:
  - first Python install about 72 s;
  - npm install of a real repository about 135 s;
  - the first image pull takes longer.
- Supported stacks: Python (requirements files, `pyproject.toml`) and Node (`package.json`), at the
  project root or in first-level folders. Other languages are not executed. yarn and pnpm
  lockfiles are ignored and npm is used. Python projects that need system libraries not in
  `python:3.12-slim` may fail to install in Docker.
- npm install scripts are off by default (`--ignore-scripts`). Packages that need them (native
  modules) need `allow_install_scripts=true`.
- The installs run with network access; running, testing and linting in Docker have no network.
  Apps that need the internet at run time will fail in Docker.
- A published port is only for `run`, is bound to `127.0.0.1`, and the app must listen on
  `0.0.0.0` inside Docker. npm script arguments may not contain shell metacharacters.
- Lint needs the install step first (it installs `ruff`; Node uses the project's own lint
  script). Projects without a lint script have no Node lint command.
- One execution per project at a time; `EXECUTION_MAX_CONCURRENT` (2) overall.
- Test and lint result parsing is best-effort. JUnit XML (pytest) is exact. Console parsers cover
  pytest, node:test/TAP, mocha, jest, vitest, ruff and eslint. For other tools only the exit code
  and output are shown.
- Output kept in the database is capped (`EXECUTION_OUTPUT_MAX_CHARS`; the head and the tail are
  kept). The full log is capped by `EXECUTION_LOG_MAX_BYTES`.
- AI debugging stops after `MAX_CORRECTION_ATTEMPTS` (3) per failure chain. It can only fix what
  the error output points to and what fits in a free-tier request.

## Frontend

- Frontend tests cover the main screens' logic with a faked backend (Vitest, 12 tests). The full
  flows were verified by driving the real app in a browser (see BACKEND_TEST_REPORT.md §4); there
  is no automated browser test suite in the repository.
- The access token is kept in `sessionStorage`, so each new browser tab needs a sign-in (outside
  demo mode) and closing the tab signs out.
- No email verification or password reset (an account is local to this computer). Changing the
  password does not sign out other open tabs; their tokens stay valid until they expire.
- Demo mode (`DEMO_AUTO_LOGIN`) works only when the browser and the backend are on the same
  computer, so not through the container (`docker compose`): create an account there.
- English only. The layout was checked at 390 px (phone) and 1360 px wide; tablets in between use
  the same responsive rules but were not checked separately.
- Long-running pages poll or stream from the server. The technical output view shows the stored
  part of a log (head and tail).

## Container (docker compose)

- The image was built and checked locally only (a real AI build plus its tests inside the container passed). In the container, project code runs with the
  restricted runner inside the container (no Docker socket is mounted, by design), so each run
  still asks for consent and Docker-level limits per run (no network, read-only root) do not
  apply there; the container itself is the boundary.
- `docker compose down -v` deletes all app data in the volume without asking.
