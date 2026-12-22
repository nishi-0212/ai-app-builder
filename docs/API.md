# API reference

Generated from the backend's OpenAPI schema (AI App Builder 0.1.0) by `scripts/export_api_docs.py`; the machine-readable schema is in [openapi.json](openapi.json) and the interactive version at http://localhost:8000/docs while the backend runs.

**Authentication**: every endpoint except health, register and login needs `Authorization: Bearer <access_token>` from `POST /api/users/login`. Other users' projects answer 404.

**Errors** are JSON: `{"error": {"code": ..., "message": ..., "details": {...}}}` with status 400 (invalid or needs explicit approval), 401, 403, 404, 409 (conflict / wrong state / needs consent), 422 (validation), 429 (rate or usage limit), 502/503 (AI providers failed or unavailable).

**Background jobs**: long operations answer 202 with a `job_id`; follow `GET /api/jobs/{job_id}/events` (Server-Sent Events) or poll `GET /api/jobs/{job_id}`.

## Endpoints

### Health

| Method | Path | Summary |
|---|---|---|
| GET | `/api/health` | Fast liveness/readiness check: application, database and workspace folders. |
| GET | `/api/health/system` | Detect local tooling needed by later phases (Git, Docker, Node, Redis). |

### Users and usage

| Method | Path | Summary |
|---|---|---|
| POST | `/api/users/demo-session` | Local demo mode: a session for the built-in demo user, without a sign-in screen. |
| POST | `/api/users/login` | Login |
| GET | `/api/users/me` | Me |
| POST | `/api/users/me/password` | Change Password |
| POST | `/api/users/register` | Register |
| GET | `/api/users/usage` | Usage |

### AI providers and models

| Method | Path | Summary |
|---|---|---|
| GET | `/api/ai/models` | Free models discovered from each configured provider. |
| POST | `/api/ai/models/select` | Validate the model against the provider's live free-model list, then save it for this user. |
| GET | `/api/ai/providers` | Static provider configuration. Never includes credentials. |
| GET | `/api/ai/selection` | Get Selection |
| PUT | `/api/ai/selection` | Save the default AI choice: automatic (no provider/model), or a provider and one of its free models, plus whether cloud providers may be used at all. |
| GET | `/api/ai/status` | Live connectivity check of each provider (cached for a few seconds unless refresh=true). |
| POST | `/api/ai/test` | Send a real prompt through the provider manager (counts towards usage). |
| POST | `/api/ai/test/stream` | Same as /test but streamed as Server-Sent Events (start, delta..., end / error). |

### Projects and files

| Method | Path | Summary |
|---|---|---|
| GET | `/api/projects` | List Projects |
| DELETE | `/api/projects/{project_id}` | Delete a project and its files. Requires ``confirm=<project name>`` as explicit approval. |
| GET | `/api/projects/{project_id}` | Get Project |
| PATCH | `/api/projects/{project_id}` | Rename a project or change its description (files on disk are not moved). |
| GET | `/api/projects/{project_id}/conversations` | Conversations |
| GET | `/api/projects/{project_id}/download` | The project's files as a zip (without git history, installed packages or caches). |
| GET | `/api/projects/{project_id}/files` | List Files |
| GET | `/api/projects/{project_id}/files/content` | Read File |

### Application generation

| Method | Path | Summary |
|---|---|---|
| POST | `/api/projects/generate` | Start generating a new application from a natural-language description. |
| POST | `/api/projects/{project_id}/generate/clarify` | Answer the clarification questions of a paused generation and continue it. |
| POST | `/api/projects/{project_id}/generate/retry` | Resume a failed or cancelled generation from its last completed stage. |
| GET | `/api/projects/{project_id}/generation` | The full record of the latest generation: requirements, architecture, file plan, files and validation. |

### GitHub repositories

| Method | Path | Summary |
|---|---|---|
| POST | `/api/github/connect` | Validate, clone and analyse a GitHub repository (background job). The remote is never modified. |
| GET | `/api/github/{project_id}/file` | Index entry for one file: symbols (functions, classes, components...), imports and facts. |
| POST | `/api/github/{project_id}/reanalyze` | Re-scan the local clone (no network access) and rebuild the summary. |
| GET | `/api/github/{project_id}/status` | Repo Status |
| GET | `/api/github/{project_id}/structure` | Directory tree of the indexed repository with language/category per file. |
| GET | `/api/github/{project_id}/summary` | Structured codebase summary (languages, frameworks, dependencies, entry points, routes, models) plus the AI narrative. |
| DELETE | `/api/github/{project_id}/token` | Delete the saved (encrypted) access token. |

### Code modification

| Method | Path | Summary |
|---|---|---|
| GET | `/api/projects/{project_id}/changes` | List Changes |
| POST | `/api/projects/{project_id}/changes/apply` | Approve and apply a pending proposal: checkpoint, write the files, commit locally (never pushed). |
| POST | `/api/projects/{project_id}/changes/reject` | Reject Change |
| POST | `/api/projects/{project_id}/changes/revert` | Roll an applied modification back to its checkpoint (as a new local commit). |
| GET | `/api/projects/{project_id}/changes/{modification_id}` | Plan, retrieved context, per-file diffs, validation report and the approvals the apply call needs. |
| GET | `/api/projects/{project_id}/changes/{modification_id}/diff` | The whole proposal as one unified diff (text/x-diff). |
| GET | `/api/projects/{project_id}/history` | Branch, working tree, local commits (with the modification that made them) and modification records. |
| GET | `/api/projects/{project_id}/history/{commit}/diff` | Commit Diff |
| POST | `/api/projects/{project_id}/modify` | Start preparing a modification proposal (background job). Nothing in the project changes until approved. |

### Execution, testing and AI debugging

| Method | Path | Summary |
|---|---|---|
| POST | `/api/projects/{project_id}/debug` | AI-assisted debugging of a failed run/test/lint: the error is analysed, the files it names are retrieved, and the AI proposes a fix as a normal modification (review the diff, then apply with ``run_tests=true`` to re-run the failing command). Limited to ``MAX_CORRECTION_ATTEMPTS`` fixes per failure chain. |
| GET | `/api/projects/{project_id}/environment` | Detected components (stack, dependencies, run/test/lint commands, install steps), install state, and the execution backend that would be used (Docker, or the restricted host runner). |
| GET | `/api/projects/{project_id}/executions/{execution_id}` | Get Execution |
| GET | `/api/projects/{project_id}/executions/{execution_id}/log` | The full captured log (stdout, with stderr lines marked), up to the configured size cap. |
| POST | `/api/projects/{project_id}/executions/{execution_id}/stop` | Stop a running execution: its whole process tree (or container) is killed. |
| POST | `/api/projects/{project_id}/install` | Install dependencies into an environment outside the project folder. Requires ``approve=true``; without it the response (400) lists exactly what would run. |
| GET | `/api/projects/{project_id}/logs` | Executions, newest first, with captured stdout/stderr (tail), exit code, duration and parsed results. |
| POST | `/api/projects/{project_id}/run` | Run the application (background job, time-limited). Follow it at ``events_url``; stop it with ``POST /executions/{id}/stop``. |
| GET | `/api/projects/{project_id}/status` | What is running now (and whether a server accepts connections), plus the latest result of each kind. |
| POST | `/api/projects/{project_id}/test` | Run the project's tests (``kind=test``) or linter (``kind=lint``); results are parsed into a summary. |

### Background jobs

| Method | Path | Summary |
|---|---|---|
| GET | `/api/jobs` | List Jobs |
| GET | `/api/jobs/{job_id}` | Get Job |
| POST | `/api/jobs/{job_id}/cancel` | Cancel Job |
| GET | `/api/jobs/{job_id}/events` | Server-Sent Events: ``progress`` events, then one ``end`` event with the final job state. |
| GET | `/api/jobs/{job_id}/logs` | Job Logs |

## Request bodies

### `POST /api/users/login` - UserCredentials

| Field | Type | Required | Description |
|---|---|---|---|
| `email` | string | yes |  |
| `password` | string | yes |  |

### `POST /api/users/me/password` - PasswordChange

| Field | Type | Required | Description |
|---|---|---|---|
| `current_password` | string | yes |  |
| `new_password` | string | yes |  |

### `POST /api/users/register` - UserRegister

| Field | Type | Required | Description |
|---|---|---|---|
| `email` | string | yes |  |
| `password` | string | yes |  |

### `POST /api/ai/models/select` - ModelSelectIn

| Field | Type | Required | Description |
|---|---|---|---|
| `provider` | string | yes |  |
| `model` | string | yes |  |
| `allow_external_providers` | boolean | null |  | Set False to restrict all of your AI work to local providers. |

### `PUT /api/ai/selection` - SelectionIn

| Field | Type | Required | Description |
|---|---|---|---|
| `provider` | string | null |  |  |
| `model` | string | null |  |  |
| `allow_external_providers` | boolean |  |  (default `true`) |

### `POST /api/ai/test` - AITestIn

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | yes |  |
| `system` | string | null |  |  |
| `provider` | string | null |  |  |
| `model` | string | null |  |  |
| `json_mode` | boolean |  |  (default `false`) |
| `local_only` | boolean |  |  (default `false`) |
| `max_output_tokens` | integer |  |  (default `512`) |
| `temperature` | number |  |  (default `0.2`) |

### `POST /api/ai/test/stream` - AITestIn

Same body as above (AITestIn).

### `PATCH /api/projects/{project_id}` - ProjectUpdate

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | null |  |  |
| `description` | string | null |  |  |

### `POST /api/projects/generate` - GenerateIn

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | yes | Natural-language description of the application to build |
| `name` | string | null |  | Project name (derived if omitted) |
| `provider` | string | null |  | Preferred AI provider for this run |
| `model` | string | null |  | Preferred model on that provider |
| `local_only` | boolean |  | Use only local AI (Ollama) for this project (default `false`) |
| `clarification_mode` | `ask` / `assume` |  | 'ask': stop and ask when essential details are missing. 'assume': continue with stated defaults. (default `"ask"`) |

### `POST /api/projects/{project_id}/generate/clarify` - ClarifyIn

| Field | Type | Required | Description |
|---|---|---|---|
| `answers` | list[ClarificationAnswer] | yes |  |

### `POST /api/github/connect` - GitHubConnectIn

| Field | Type | Required | Description |
|---|---|---|---|
| `repository_url` | string | yes | https://github.com/<owner>/<repo>, or git@github.com:<owner>/<repo>.git |
| `branch` | string | null |  | Branch to clone (default branch if omitted) |
| `token` | string | null |  | GitHub personal access token for private repositories (https only). Never returned. |
| `save_token` | boolean |  | Keep the token, encrypted, for later remote checks. Otherwise it is discarded. (default `false`) |
| `name` | string | null |  |  |
| `allow_external_ai` | boolean |  | Consent to send this repository's analysis to cloud AI providers. Without it, a private repository is processed by local AI (Ollama) only. (default `false`) |
| `local_only` | boolean |  | Use only local AI for this project, even if public (default `false`) |
| `ai_summary` | boolean |  | Ask the AI for a narrative summary after analysis (default `true`) |

### `POST /api/github/{project_id}/reanalyze` - ReanalyzeIn

| Field | Type | Required | Description |
|---|---|---|---|
| `ai_summary` | boolean |  |  (default `true`) |

### `POST /api/projects/{project_id}/changes/apply` - ApplyIn

| Field | Type | Required | Description |
|---|---|---|---|
| `modification_id` | integer | yes |  |
| `approve_deletions` | boolean |  | Required when the proposal deletes files (default `false`) |
| `approve_replacements` | boolean |  | Required when the proposal rewrites most of an existing file (default `false`) |
| `accept_validation_errors` | boolean |  | Apply even though validation still reports errors (default `false`) |
| `run_tests` | boolean |  | After applying, run the tests (for an AI debugging fix: re-run the failing command) (default `false`) |
| `allow_host_execution` | boolean |  | With run_tests: accept the restricted host runner when Docker is not available (default `false`) |

### `POST /api/projects/{project_id}/changes/reject` - ModificationRef

| Field | Type | Required | Description |
|---|---|---|---|
| `modification_id` | integer | yes |  |

### `POST /api/projects/{project_id}/changes/revert` - ModificationRef

Same body as above (ModificationRef).

### `POST /api/projects/{project_id}/modify` - ModifyIn

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | yes | What to change, in plain language |
| `provider` | string | null |  | Preferred AI provider (falls back to others) |
| `model` | string | null |  |  |
| `local_only` | boolean |  | Use only local AI (Ollama) for this request (default `false`) |

### `POST /api/projects/{project_id}/debug` - DebugIn

| Field | Type | Required | Description |
|---|---|---|---|
| `execution_id` | integer | yes |  |
| `provider` | string | null |  |  |
| `model` | string | null |  |  |
| `local_only` | boolean |  |  (default `false`) |

### `POST /api/projects/{project_id}/install` - InstallIn

| Field | Type | Required | Description |
|---|---|---|---|
| `component` | string | null |  | Folder of the component ('' = project root); default: the root one |
| `stack` | `python` / `node` | null |  | When a folder has both |
| `allow_host_execution` | boolean |  | Accept running on this computer with the restricted host runner when Docker is not available (default `false`) |
| `approve` | boolean |  | Explicit approval: install downloads and runs package code (default `false`) |
| `allow_install_scripts` | boolean |  | npm only: also run packages' install scripts (off by default) (default `false`) |

### `POST /api/projects/{project_id}/run` - RunIn

| Field | Type | Required | Description |
|---|---|---|---|
| `component` | string | null |  | Folder of the component ('' = project root); default: the root one |
| `stack` | `python` / `node` | null |  | When a folder has both |
| `allow_host_execution` | boolean |  | Accept running on this computer with the restricted host runner when Docker is not available (default `false`) |
| `command` | string | null |  | Command key from GET /environment |
| `args` | list[string] |  |  |
| `timeout_seconds` | integer | null |  |  |
| `port` | integer | null |  | For servers: port to give the app (published on 127.0.0.1 only) |

### `POST /api/projects/{project_id}/test` - TestIn

| Field | Type | Required | Description |
|---|---|---|---|
| `component` | string | null |  | Folder of the component ('' = project root); default: the root one |
| `stack` | `python` / `node` | null |  | When a folder has both |
| `allow_host_execution` | boolean |  | Accept running on this computer with the restricted host runner when Docker is not available (default `false`) |
| `kind` | `test` / `lint` |  |  (default `"test"`) |
| `command` | string | null |  |  |
| `args` | list[string] |  |  |
| `timeout_seconds` | integer | null |  |  |

