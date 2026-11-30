# Patchwork: project context and agent instructions

Verified by source inspection and isolated custom-image tests on 2026-11-30. Paths below are relative to the repository root. This document describes the implementation, including its gaps; it does not certify a live deployment. Update it when changing the contracts or workflows it describes.

## 1. Project Overview

Local real integration verification now exists in
`backend/test/local_integration/run_local.ps1` (Docker Desktop Linux only). It
found and fixed read-only-root archive upload and tmpfs report capture in
`lifecycle/execution.py`; RPC tolerates worker disconnect after cleanup. Real
Node execution, Redis/RQ/non-root socket worker, resource boundaries, isolation,
and controlled recovery scenarios passed locally. See
`docs/testing/local_lifecycle_verification.md` for exact PASS/NOT TESTED/BLOCKED
coverage and retained initial failures. No separate Linux server was accessed.
This supersedes older blanket statements that no real Docker tests were run;
build handlers and broader release verification remain incomplete.

Latest lifecycle increment: `lifecycle/controller.py`, `execution.py`,
`__main__.py` and `pool_admin.py` now implement execution/pool handlers and a
Linux entry point. Admin pool HTTP routes call the peer-authorized admin socket;
the standalone old pool daemon refuses startup. Node/static image layouts now
require rebuilds for runtime labels and isolated workspaces. Build handlers are
still absent; Linux/Docker/Redis integration remains unverified. This checkout is
still not a complete deployable release. See `docs/testing/execution_lifecycle.md`.
Older statements below that execution/controller handlers are wholly absent are
superseded by this note; historical pool walkthroughs remain historical.

Submission admission was hardened in `services/submission_policy.py`,
`submission_queue.py`, `request_limits.py`, `dependencies/deps.py` and
`schema/ticketSchema.py`. API keys now require configured SHA-256 hashes mapped to
stable client IDs; anonymous mode requires explicit development opt-in. Requests
require an active pool, bounded safe paths/limits, no dependency installation or
base_ref, and configured callback endpoints. Ownership and RQ enqueue share one
Redis transaction. See `docs/testing/submission_security.md` for configuration and
compatibility changes. Older authentication/validation descriptions below are
historical; source and this note take precedence. The user has now authorized
incremental execution-security implementation, but not deployment operations.

Lifecycle implementation status: this is an **incomplete, non-deployable migration**.
`backend/lifecycle/ledger.py` provides the SQLite ownership core. `rpc.py` and
`client.py` add role-restricted Linux peer-credential transport. Submission and
build job adapters now call the controller instead of Docker, and worker startup
requires `--role submission` or `--role build`. No controller execution/build
handlers or runnable controller service are wired yet; unavailable controller
operations fail closed. Legacy pool/admin Docker paths remain pending migration.
The execution/pool walkthroughs below describe the previous baseline, not a working
new controller deployment. Do not deploy this intermediate checkout. See
`docs/testing/controller_worker_boundary.md` and `docs/testing/lifecycle_ledger.md`.

Patchwork provides queued execution of submitted source files in warm Docker containers, plus an administrator console for execution images and container pools. The product context is a ticket-based coding sandbox. **This checkout implements an execution service and admin console, not a complete learner-facing ticket platform:** there are no challenge entities, learner accounts, assignment workflows, code editor, submission form, or test-score UI in the checked-in frontend.

The critical distinction is between running a caller-supplied shell command and grading a solution: the former exists; structured test-case evaluation, report ingestion, and pass/fail counts do not.

## 2. Core Architecture

```text
Browser admin console (React/Vite)
  -> /api/admin/* through Vite development proxy
  -> FastAPI routes -> JSON image definitions / Redis pool definitions
                         -> RQ image_builds -> Docker SDK image builder

External execution client (no submission UI in this checkout)
  -> POST /v1/execute -> Redis ownership/idempotency keys
  -> RQ submission_queue -> tasks.tasks.run_submission
  -> Redis idle-to-busy claim -> Docker exec in warm container
  -> RQ result -> GET /v1/status/{job_id}
              -> optional worker-host HTTP callback

Separate pool daemon -> Redis pool definitions/counts -> Docker provisioning/reaping
```

API, RQ worker, and pool daemon are separate processes. They must agree on Redis and Docker daemon endpoints. API and build worker must also share the same writable image-definition directory. Containers are reused; there is no fresh container per submission.

## 3. Technology Stack

| Area | Verified implementation |
|---|---|
| Frontend | JavaScript ES modules, JSX, React/React DOM `^19.2.8`, Vite `^8.2.2`, React Vite plugin `^6.1.0`, Oxlint `^1.79.0`; see `frontend/package.json` |
| Frontend runtime | Locked Vite 8.2.2 requires Node `^20.19.0 || >=22.12.0` in `frontend/package-lock.json`; no repository-wide Node version file |
| Backend | FastAPI 0.139.0, Pydantic 2.13.4, pydantic-settings 2.14.2, Uvicorn 0.51.0; pinned in `backend/requirements.txt` |
| Jobs/storage | Redis client 8.0.1, RQ 2.10.0, local JSON definitions; no implemented relational database layer |
| Container integration | Docker Python SDK 7.2.0; `docker.from_env()` |
| Authentication | bcrypt 4.3.0 and random server-side session tokens for admins; separate execution-client auth stub |
| HTTP clients | HTTPX async registry lookups; Requests synchronous callbacks |
| Backend image | `backend/Dockerfile`: Python 3.11 slim, Uvicorn on port 8000 |
| Execution images | Python 3.12.11 slim Bookworm and Node 22 Bookworm slim; distinct from backend Python |

SQLAlchemy, aiosqlite, python-jose, and passlib appear in the backend dependency manifest, but the application source inspected does not use them for database models, JWT authentication, or persistence. Installed dependencies alone are not proof of an implemented feature.

## 4. Repository Structure

```text
backend/
  main.py                   FastAPI assembly, CORS/security middleware, health
  config/settings.py        BaseSettings and centralized defaults
  dependencies/             Execution client auth and admin sessions
  routes/                   Execution, admin auth, images, packages, pools
  schema/                   Pydantic request/response models; package regexes
  services/                 Registry lookup and generated Docker image builds
  storage/                  Local JSON image definitions and Redis pool records
  tasks/tasks.py            Submission file transfer, command execution, webhook
  tasks/pool/               Redis container checkout and separate pool daemon
  worker/                   RQ entry point and asynchronous image-build function
  saved_docker_images/      Checked-in example/runtime image definition JSON
  test/                     Isolated custom-image suite plus three legacy manual scripts
docker/
  django/                   Static Python execution Dockerfile and requirements
  express/                  Static Node Dockerfile, package manifest and lock
frontend/
  src/                      Admin components, auth context, API wrapper, CSS
  public/                   Public assets
  package.json              Development/build/lint/preview scripts
  vite.config.js            React plugin and admin API development proxy
docs/testing/               Manual guides for builds, images UI and pools
```

There is no checked-in root README, Compose stack, systemd unit, CI workflow, migration directory, or ORM model directory. Focused tests use Python unittest and Node's built-in test runner; `frontend/README.md` is mostly Vite template documentation.

Reference checking found no frontend imports/usages of `frontend/src/App.css`, `frontend/src/assets/hero.png`, `frontend/src/assets/react.svg`, or `frontend/src/assets/vite.svg` in the current entry/component chain. Treat these as apparently unreferenced template assets, not permission to delete them. Active styles enter through `main.jsx` (`index.css`), `Shell.jsx` (`admin.css`), and `Login.jsx` (`Login.css`).

## 5. Frontend Architecture

Entry chain: `frontend/index.html` -> `frontend/src/main.jsx` -> `App.jsx` -> `AuthProvider`/`AppContent` -> `Login` or `Shell`. React StrictMode is enabled.

| Module | Responsibilities |
|---|---|
| `frontend/src/AuthContext.jsx` | `checkAuth()` calls `/api/admin/me`; exposes `login`, `logout`, loading/authenticated state; listens for `auth:expired` |
| `frontend/src/Login.jsx` | Username/password form and inline login error/loading state |
| `frontend/src/Shell.jsx` | Hand-written History API router; sidebar; image/pool list/detail selection |
| `frontend/src/api.js` | `apiFetch()` and named image, dependency, registry, pool, and container API helpers |
| `frontend/src/ImageList.jsx` | List/create/delete definitions; lowercase name validation; polls every 2.5 seconds when a known image has an active build; refreshes on focus/visibility |
| `frontend/src/ImageDetail.jsx` | Metadata, dependency lookup/version selection/removal, preview, build trigger, status/log display and clipboard copy |
| `frontend/src/ImageTesting.jsx` | Testing Configuration section, application dependency controls excluding built-ins, and complete generated-file preview |
| `frontend/src/PoolList.jsx` | Create pool from available images, scale ceiling, delete, suspend/activate; polls every 2.5 seconds and refreshes on focus/visibility |
| `frontend/src/PoolDetail.jsx` | Container states, memory/start time, aggregate memory, delete/force delete, suspend/activate; sequential polling five seconds after the preceding fetch completes |
| `frontend/src/utils/logCleaner.js` | `cleanLog()` strips ANSI terminal escapes and resolves carriage-return overwrites |

Routing has no React Router dependency: `/` normalizes to `/images`; `/images`, `/images/:name`, `/pools`, and `/pools/:name` are parsed in `Shell`. Navigation uses `pushState`, `popstate`, and URI-encoded names. Login is a conditional view, not a dedicated `/login` route. Unknown paths generally fall through to an image/pool list rather than a dedicated 404 page.

State is local `useState`/effects/refs plus the authentication context. No Redux, external query cache, WebSocket, or server-side rendering is implemented. Image detail polls every **2 seconds** while queued/building, refreshes on focus, and debounces package lookup by 300 ms. Logs are shown as React text in `<pre>` after cleaning, not rendered as HTML.

All checked-in API helpers target admin endpoints. There is no frontend call to `/v1/execute` or `/v1/status`, code editor library, learner ticket management, execution stdout viewer, or grading results component.

## 6. Backend Architecture

`backend/main.py` calls `load_dotenv()` before importing routes, creates `app = FastAPI()`, registers middleware, and includes routers. It has no application lifespan orchestration to start workers or pools. Imports of submission/pool modules construct Docker clients; importing `main` is not a guaranteed infrastructure-free operation.

| Layer/module | Important responsibilities and symbols |
|---|---|
| `backend/routes/tickets.py` | `submit_ticket`, `get_status`; async/sync Redis clients; RQ submission enqueueing |
| `backend/routes/admin.py` | `login`, `logout`, `get_me`; bcrypt verification and process-local login rate limiting |
| `backend/dependencies/auth.py` | `create_session`, `invalidate_session`, `get_current_admin`, lazy expiry purge |
| `backend/dependencies/deps.py` | `verify_client` for the execution API only |
| `backend/routes/admin_images.py` | Definition CRUD, dependency resolution, build preview, queued build trigger |
| `backend/routes/admin_packages.py` | Authenticated npm/PyPI exact-package lookup endpoints |
| `backend/routes/admin_pools.py` | Pool CRUD/scaling/state, Docker existence checks, stats/individual container deletion |
| `backend/storage/image_defs.py` | Definition validation/sanitization and atomic JSON replacement |
| `backend/storage/pool_defs.py` | Redis definitions and default-pool seeding |
| `backend/services/image_build.py` | Pure build-context generation, content hash, Docker build and temp-directory cleanup |
| `backend/services/image_testing.py` | Authoritative pinned testing configuration, conditional framework integrations, canonical dependency merging |
| `backend/worker/build_job.py` | `run_image_build` status/log/tag persistence and old-tag cleanup |
| `backend/tasks/tasks.py` | Actual submission execution; see lifecycle below |

Routes act as controllers; there is no separate controller class layer. Storage helpers are the repository-like boundary, with plain dictionaries rather than ORM entities. Submission execution calls Docker directly rather than passing through a generic execution service abstraction.

Pydantic models in `backend/schema/` validate request types. Application errors generally use `HTTPException(detail=...)`; validation uses FastAPI's normal 422 response. Storage raises `ValueError` where applicable. Worker execution errors usually become `{"error": ...}` results instead of raised RQ failures. Logging mixes `print` for pool/execution events and Python `logging` for builds/storage; no unified structured logging, trace IDs, or global exception handler is configured.

Async endpoints are used for submit/idempotency and registry lookups. Most admin endpoints are synchronous. `submit_ticket` still calls synchronous RQ enqueueing inside an async endpoint. Do not assume every I/O operation uses asyncio.

### Authentication and middleware

- Admin login reads `ADMIN_USERNAME` and `ADMIN_PASSWORD_HASH` from the environment; both are required. Username comparison uses `hmac.compare_digest`; password verification uses bcrypt. There are no source-defined working default credentials.
- Five failed login attempts per IP in a 300-second window cause HTTP 429. The limiter and session dictionary are process-local. Sessions expire after 12 hours, are purged lazily, and disappear on process restart; independent API processes do not share sessions.
- `admin_session` is HttpOnly, SameSite Strict, max-age 12 hours; Secure is enabled only when `ENVIRONMENT=production`. Logout requires a valid session, invalidates it, and deletes the cookie.
- All image/package/pool admin handlers depend on `get_current_admin`; `AUTH_MODE=none` does **not** disable that boundary. `/api/admin/me` returns the configured username and role `admin`; no roles database exists.
- `SplitCORSMiddleware` allows admin credentials/origins only for `http://localhost:5173` and `http://127.0.0.1:5173`. Other paths allow `*` without credentials. Preflight advertises GET/POST/PUT/DELETE/OPTIONS and Content-Type/Authorization. It omits PATCH and X-API-Key, and omits frontend cache headers; same-origin Vite proxy calls avoid CORS, direct cross-origin calls may fail.
- `SecurityHeadersMiddleware` adds `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY` to admin responses. Split CORS is registered last and is outermost; its short-circuited OPTIONS responses bypass the inner security middleware.

## 7. API and Communication

| Effective path | Methods and purpose |
|---|---|
| `/health`, `/v1/health` | GET; static `{"status":"ok"}`; no Redis/Docker/worker readiness check |
| `/v1/execute` | POST; execution submission, HTTP 202 |
| `/v1/status/{job_id}` | GET; owner-checked RQ status/result |
| `/api/admin/login`, `/logout`, `/me` | POST login, POST logout, GET current admin (all under `/api/admin`) |
| `/api/admin/images` | GET list, POST create (201) |
| `/api/admin/images/{name}` | GET definition, DELETE definition only (204) |
| `/api/admin/images/{name}/dependencies` | POST lookup/resolve/upsert dependency |
| `/api/admin/images/{name}/dependencies/{package_name:path}` | DELETE dependency; supports scoped npm package paths |
| `/api/admin/images/{name}/preview-build`, `/build` | GET generated context; POST enqueue build (200) |
| `/api/admin/packages/npm/search`, `/pypi/search` | GET with `name` query (both under `/api/admin/packages`) |
| `/api/admin/pools` | GET list, POST create (201) |
| `/api/admin/pools/available-images` | GET defaults and successfully built definitions; registered before dynamic name routes |
| `/api/admin/pools/{name}` | GET, PATCH `max_containers`, DELETE custom pool (204) |
| `/api/admin/pools/{name}/suspend`, `/activate` | POST state transition, idempotent for same state |
| `/api/admin/pools/{name}/containers` | GET pool plus inspected container rows |
| `/api/admin/pools/{name}/containers/{container_id}` | DELETE; optional `force=true` for busy container |

FastAPI's default `/docs` and `/openapi.json` remain enabled. Responses are typed objects/lists, not a universal envelope. Definitions return full `build_log`; there is no separate streamed log endpoint.

`frontend/src/api.js` uses relative URLs with `credentials: 'same-origin'`, `cache: 'no-store'`, JSON/cache-control headers. HTTP errors become `{data:null,error,status}`; 401 dispatches `auth:expired`. Successful responses become `{data,error:null,status}`; 204 has null data. Network errors and JSON parse failures are not caught by `apiFetch`, and many callers lack a catch/finally. `AuthContext` uses fetch directly rather than this wrapper.

`frontend/vite.config.js` proxies only `/api/admin` to `http://127.0.0.1:8000` with `changeOrigin`. It does not proxy `/v1`. There is no frontend API-base environment variable or production reverse-proxy configuration checked in.

## 8. Code Submission Lifecycle

1. **Client:** An external caller sends JSON to `POST /v1/execute`. The frontend supplies no corresponding workflow.
2. **Validation/auth:** `ExecuteRequest` validates field types; `verify_client` returns `anonymous` for `AUTH_MODE=none`. In `api_key` mode it accepts any nonempty header starting `ptch_` and derives `client_id` from it; quota 100 is returned but never enforced. There is no persistent key lookup.
3. **Idempotency:** `submit_ticket` converts UUID to string and runs Redis `SET idempotency:{uuid} pending NX EX 172800`. The key is global, not namespaced by client. A duplicate requires a matching `job_owner:{uuid}`; mismatched/missing ownership returns 403. Matching retries return the same ID and a literal `queued` response without comparing payloads or checking current RQ state.
4. **Ownership/job creation:** New requests separately write `job_owner:{uuid}` with a two-day TTL, serialize with `model_dump(mode='json')`, then enqueue `tasks.tasks.run_submission(req_dict)` on `submission_queue`, using UUID as RQ job ID. No SQL submission record is created and no image/pool validity check occurs here.
5. **Response:** Returns `job_id`, `status:"queued"`, `poll_url:"/v1/status/{uuid}"`. Enqueue failure has no rollback of the Redis reservation/owner keys.
6. **Worker:** `backend/worker/run_worker.py` starts one `SimpleWorker` consuming `submission_queue` and `image_builds`; one job runs at a time per worker process.
7. **Image/acquisition:** `run_submission` reads `image_tag` directly and checks nonempty tag/command. It calls `acquire_container(image_tag, timeout_seconds=limits.timeout_seconds)`. It does not resolve runtime from image definitions or use `base_ref`. Acquisition waits for a previously provisioned container; it does not create one on demand.
8. **Exclusive checkout:** `acquire_container` checks suspension, samples idle members with `SRANDMEMBER`, and returns only after successful atomic `SMOVE idle -> busy`. It retries with random 50-200 ms sleeps until the acquisition deadline. Suspended/missing capacity errors are returned as error results and optionally sent by webhook.
9. **Workspace preparation:** Worker looks up the Docker container and starts timing **after acquisition**. `cleanup_submission_files` runs `rm -rf /workspace/{filename}` for each file in the incoming request. It does not enumerate all leftovers from the previous request.
10. **Transfer:** `write_files_to_container` creates an in-memory UTF-8 tar with caller-provided filenames, base64 encodes it, then invokes `sh -c 'echo <base64> | base64 -d | tar -x -C /workspace'`. The code intentionally bypasses `put_archive` due to the reported read-only-rootfs issue. No filename containment, total size, or file-count limits are validated.
11. **Dependencies:** No per-submission installation occurs. Dependencies must already exist in the chosen image; request `dependencies` is unused.
12. **Tests/command:** `container.exec_run(["sh","-c",test_command], workdir="/workspace")` executes exactly the supplied command. No test-command selector, trusted test injection, execution deadline, or per-request resource update is applied.
13. **Output:** Docker exec output is collected as one byte stream and decoded with replacement into `stdout`; normal-path `stderr` is always an empty string. Exit code is returned. No output cap or report-file collection exists.
14. **Normal cleanup:** Deletes only the same requested filenames, then records `workspace_creation_time`, `execution_time`, `workspace_cleanup_time`, and `total_worker_time` (seconds). Total excludes queue/acquisition wait, callback, and release.
15. **Callback:** `_dispatch_webhook` synchronously POSTs from the worker host with a five-second Requests timeout before returning; while this occurs the acquired container remains busy. The comment says fire-and-forget, but execution blocks for the HTTP call.
16. **Release/failure:** Ordinary exceptions produce `{"error":"Execution failed: ..."}`. `finally` always attempts `release_container`, an atomic `SMOVE busy -> idle`, even after transfer/execution/cleanup failure. No quarantine, workspace recreation, process cleanup, or automatic destruction on job failure exists. A release exception can override the result.
17. **Persistence/status:** RQ stores the returned dictionary. There is no explicit submission status database. A returned error can mean RQ `finished` while the API interprets it as failed; uncaught errors produce RQ failure records.
18. **Retrieval:** `get_status` checks ownership, fetches `Job`, maps RQ states, and copies output/metrics. Metrics become response `metadata`; worker total time becomes integer milliseconds. An external caller polls; no checked-in frontend consumes these results.

**Status mismatch:** a nonzero test exit returns a normal result, so RQ finishes and polling reports `completed` with a nonzero `exit_code`; the webhook reports `failed`. Clients must inspect exit code. The schema's `timeout` status is never emitted by the route mapping.

## 9. Execution API

Canonical models: `backend/schema/ticketSchema.py`; actual usage: `backend/routes/tickets.py` and `backend/tasks/tasks.py`.

| Request field | Validation/default | Actual behavior |
|---|---|---|
| `idempotency_key` | Required UUID | Global reservation/owner keys, RQ job ID and callback job ID |
| `image_tag` | Required string | Exact Redis pool/Docker tag lookup; no allowlist or definition lookup |
| `base_ref` | Optional string, null | Accepted and serialized; ignored by worker |
| `files` | Nonempty list of `{filename:str,content:str}` | Text tar extraction and same-name cleanup; filename/content may be empty strings; no path/size constraints |
| `test_command` | Required string | Caller-controlled `sh -c`; empty string rejected only in worker |
| `dependencies` | String list, empty | Accepted but ignored; separate admin image dependency flow exists |
| `limits.timeout_seconds` | Integer, default 10 | Pool acquisition wait only; not command execution timeout |
| `limits.memory_mb` | Integer, default 256 | Ignored; provisioning hardcodes 256m |
| `limits.pids_limit` | Integer, default 256 | Ignored; provisioning hardcodes 256 |
| `callback_url` | Optional Pydantic `HttpUrl` | Worker-host POST; no destination allowlist/private-network filtering |
| `metadata` | Dictionary, empty | Serialized but unused/not echoed; response metadata is execution timing |

Limits have no positive/minimum/maximum bounds. Unknown model fields use Pydantic's default ignore behavior; there is no explicit `extra='forbid'` contract. Duplicate submissions do not verify payload equivalence or refresh key TTLs.

`JobStatusResponse` contains `job_id`, status (`queued/running/completed/failed/timeout`), nullable `exit_code/stdout/stderr/execution_time_ms`, and metadata. RQ mapping: queued/deferred/scheduled -> queued; started -> running; finished -> completed; stopped/canceled/failed/unknown -> failed. Error results become failed with the error in stderr; RQ exceptions expose `job.exc_info` as stderr. Missing owner, wrong owner, or failed job fetch returns 404.

Webhook JSON includes job ID, completed/failed status, exit code, stdout, stderr (or error), metrics metadata, and optional execution time. HTTP failure responses are not checked, no retry/signature exists, and transport errors are only printed. Worker termination can prevent a callback entirely.

## 10. Automated Testing Infrastructure

### Submitted-code runtimes

| Image source | Installed runtime/test tooling | Command/report behavior |
|---|---|---|
| `docker/django/Dockerfile` + `docker/django/requirements.txt` | Python 3.12.11; Django 5.2.6, DRF 3.16.1, pytest 8.4.1, pytest-django 4.11.1, pytest-json-report 1.5.0 | No project/settings/tests baked in; caller supplies files and command, e.g. `pytest` with its own Django configuration |
| `docker/express/Dockerfile` + `docker/express/package.json` + lock | Node 22; Express 5.1.0, cors 2.8.5, dotenv 17.2.1; Jest 29.7.0 and Supertest 6.3.4 | Static package script `npm test` executes `jest --runInBand`; development dependencies are installed (`NODE_ENV=development`, omit optional only) |
| Generated custom images | Python: pytest 8.4.1 + pytest-json-report 1.5.0, optional pytest-django 4.11.1 when Django is declared. Node: Jest 29.7.0, optional Supertest 6.3.4 when Express is declared | Testing config under `/opt/patchwork`; generated Node test script; API exposes next-build configuration and successful-build snapshot; see section 11 |

All test files are just caller-supplied `files`; no trusted hidden-test retrieval or separate test-file channel exists. The execution endpoint still runs the supplied command; it does not automatically choose the image's default. Generated custom images expose default pytest/Jest JSON-report commands targeting `/workspace/test-report.json`, but the worker does not read reports or parse pass/fail totals. Only merged console output and exit code leave the worker.

There is no dedicated test-command timeout; RQ's job-level timeout is a separate mechanism and does not explicitly terminate Docker exec processes. Ordinary runtime exceptions become error dictionaries; shell failures are normal exit-code results. This supports caller-directed command execution, not a complete automated grading protocol.

### Repository tests

`backend/test/test_testing_images.py` is an isolated unittest suite for generation, legacy/API behavior, mocked builds, and pool provisioning. `frontend/test/image-testing.test.mjs` uses Node's test runner, existing Vite JSX compilation, and React server rendering for the testing UI and mocked API helpers. No additional test dependency was added. Other `backend/test/` scripts and historical manual guides remain potentially destructive; see section 20.

## 11. Admin Panel and Custom Image Builder

1. `ImageList` -> `createImage(name,runtime)` -> `create_image_def`: runtime is `python` or `node`; duplicate definition returns 409. Storage supplies draft state, timestamps, empty application dependencies, testing defaults, and null image tag/log. No runtime version picker or generic definition-edit endpoint exists.
2. `ImageDetail` searches an **exact package name**, not a registry search index, through `searchNpm`/`searchPypi`. `backend/services/npm_lookup.py` requests registry.npmjs.org metadata; `pypi_lookup.py` requests pypi.org JSON; each uses an HTTPX client timeout of five seconds. Package regexes live in `backend/schema/validators.py`.
3. Dependency POST rechecks registry existence. Absent version resolves from registry latest (fallback first listed version); explicit versions must appear in the capped 20-version response. npm uses `packaging.version` sorting/filtering, not a full npm semver resolver. PyPI ignores empty/fully yanked releases and uses stable releases before prerelease fallback. HTTP 404 means exists=false; transport/5xx errors become custom lookup exceptions/502; other HTTP/JSON errors are not fully translated.
4. Application dependencies are case-insensitively upserted using canonical registry names. DELETE validates/URL-decodes the package path and removes exact stored name matches. Changing dependency version means POSTing it again. Built-in testing package additions/removals return 409; these are version-managed separately. Django/Express application dependency changes automatically change the corresponding testing integration for the next build.
5. `preview_image_build` calls pure `generate_build_context`. The returned object contains `dockerfile`, `dependency_file_name`, `dependency_file_content`, generated `extra_files`, and `testing`. `ImageTesting` renders every generated file, including configs and testing.json; build generation uses the same function exactly once.
6. `trigger_image_build` rejects queued/building state (409), saves queued state, then enqueues `worker.build_job.run_image_build(name)` on `image_builds` with `job_timeout=1200`, `result_ttl=86400`, and `failure_ttl=86400`. It returns the definition, not an RQ build ID. There is no transaction or enqueue rollback.
7. Worker reloads the definition **when the job runs**, saves building, then calls `build_image`. Definition edits between enqueue and execution affect what gets built; there is no immutable build snapshot.
8. `build_image` computes SHA-256 over runtime and the complete generated context, takes 12 hex characters, and tags `patchwork/{sanitized-name}:{hash}`. It includes Dockerfile/base-image configuration, canonical/sorted manifests, extra files, testing pins/config and default command. It excludes timestamps, mutable job state and temp paths; dependency order does not change bytes/hash. Existing local image tag -> skips build and returns success. Mutable upstream base tags and transitive resolutions are not independently resolved into digest/lock inputs.
9. If absent, creates a `patchwork_build_*` temp directory, writes generated Dockerfile/dependency file, and calls `client.images.build(path=...,tag=...,rm=True,timeout=600)`. The 600-second Docker SDK timeout is not proof of a hard server-side build cancellation. Context cleanup uses `shutil.rmtree(...,ignore_errors=True)` in finally.
10. Docker stream/error log chunks are accumulated and returned after the blocking build call; JSON build log is written when it completes. Polling exposes state changes and the last stored log, not live streaming build output.
11. `run_image_build` saves success/failed and log; success updates `image_tag` and exact `built_testing` snapshot returned by the builder, then attempts non-forced removal of a changed old tag. Build failure leaves any prior tag/testing snapshot present. A broad BaseException catch attempts to persist failed/log and rethrows; initial reload/building writes are outside that try. Process hard-kill and enqueue failure have no guaranteed repair.
12. Successfully built definitions appear in available pool images. **Build success does not create/update a pool.** Admin must create a pool for the exact tag. Rebuilding to a new hash does not migrate an existing pool; old containers/tag references can remain.

### Generated versus maintained build files

| Artifact | Static execution images | Custom images |
|---|---|---|
| Dockerfile | Manually maintained under `docker/django/` and `docker/express/` | Hardcoded Python/Node template strings in `backend/services/image_build.py`; not read from static Dockerfiles |
| Python requirements | Maintained, includes test tools | Exact canonical/sorted `name==version` application and built-in testing pins; pytest/json-report always included |
| Node package.json | Maintained scripts, dependencies/devDependencies, CommonJS type, engines | Existing name/version/description generation plus application dependencies, built-in devDependencies, and script `jest --runInBand --config=/opt/patchwork/jest.config.cjs` |
| package-lock.json | Maintained and copied; `npm ci --omit=optional` | Not generated in host context or preview; `npm install --include=dev --omit=optional` resolves inside the image; resulting lock is not exported |
| Test configuration/command | Static npm test script; no project-specific tests/config | Generated pytest.ini or jest.config.cjs plus testing.json copied to `/opt/patchwork`; defaults described below |

`backend/services/image_testing.py:get_testing_config` is the authoritative testing policy: Python pytest 8.4.1 + pytest-json-report 1.5.0; Django dependency adds pytest-django 4.11.1. Node Jest 29.7.0; Express dependency adds Supertest 6.3.4. Mandatory pins win over older administrator-added duplicates in generated manifests without rewriting those stored declarations. Non-testing dependencies remain administrator-managed. Python package names are normalized using `[-_.]` equivalence; conflicting duplicate application versions fail generation rather than selecting arbitrarily.

Defaults: Python `pytest --json-report --json-report-file=/workspace/test-report.json`; Node `npm test -- --json --outputFile=/workspace/test-report.json`. Python sets `PYTEST_ADDOPTS=-c /opt/patchwork/pytest.ini --rootdir=/workspace`; pytest.ini sets discovery/imports to /workspace and cache to /tmp. Node script points to external Jest config with workspace root and /tmp cache. Python workspace tmpfs does not hide these files; tools are globally installed for Python and in the retained Node workspace node_modules. Django project settings must be supplied by the project/test command, not guessed. Replacing Node's baked package.json can replace its default test script; submission handling is unchanged.

Image APIs expose `testing` for the **next build**, and nullable `built_testing` for the last successful build. Legacy JSON reads derive next-build defaults without rewriting files, changing tags/status, or claiming old images contain the tools. Only an explicitly triggered successful rebuild records the new snapshot/tag. UI displays rebuild guidance for legacy images or changed testing configuration; failures retain the prior snapshot. No testing opt-out/custom-version selector is exposed. See `docs/testing/custom_image_testing.md` for operation and isolated tests.

`backend/storage/image_defs.py` stores one JSON per sanitized name. Its actual default is **`backend/saved_docker_images`**, despite comments/manual docs calling it repository-root storage. `PATCHWORK_STORAGE_DIR` overrides it at import time; use an absolute path in shared deployments. `_atomic_write` fsyncs a temp file in the same directory then `os.replace`s it. This prevents partial JSON, but does not lock concurrent read/merge/write operations. Deleting a definition deletes only JSON, not Docker images or pools.

The three checked-in definition JSON files record successful historical builds. They are examples of data shape, not evidence that those images are currently installed or that the live deployment uses those tags.

## 12. Redis and Background Workers

All application Redis clients use `settings.REDIS_HOST`, port **6379**, default database, with no configured username/password/TLS/URL/alternate port. Submission route uses async Redis for reservation plus sync Redis for RQ/status; pools use sync clients with decoded strings.

| Redis data | Purpose/lifetime |
|---|---|
| `idempotency:{uuid}` | `pending` reservation string, two-day expiry; never transitioned to a result |
| `job_owner:{uuid}` | Client identifier, two-day expiry |
| RQ-managed job/queue/registry keys | Submission and build execution state/results; rely on RQ serialization/lifecycle |
| `pool_configs` | Set of pool names, no application TTL |
| `pool_config:{name}` | Configuration hash, no application TTL |
| `pool:{image_tag}:idle`, `pool:{image_tag}:busy` | Sets containing Docker **names** (variables call them container IDs); no leases/TTL |

Entry point: `python worker/run_worker.py` from `backend/`. It uses RQ `SimpleWorker`, not Celery. Queue order is submission_queue then image_builds. One worker does not run build and submission jobs concurrently; additional worker processes are an operational choice, with no process-count configuration checked in. Switching to fork-based `Worker` alone would not create multiple simultaneous jobs in one worker.

Submission enqueue does not specify timeout, result TTL, failure TTL, or retry policy; those inherit RQ defaults. The local installed RQ source inspected matches version 2.10.0 and defines queue timeout 180 seconds, default success-result TTL 500 seconds, default failure TTL 31,536,000 seconds. These are library defaults, not explicit application configuration; confirm the deployed version/settings before operational reliance. They do not match the two-day ownership/idempotency window. Image builds explicitly override timeout/TTLs as described above.

There is no configured automatic retry/backoff, custom failed-job recovery, cancellation API, job-history database, dead-letter UI, or scheduler startup. Ordinary returned execution/build error results can be RQ successes; rethrown exceptions use RQ failure handling. Queued jobs can survive a worker restart only while Redis retains them; Redis persistence/backup policy is not checked in. No application recovery resets stuck queued/building definitions or reclaims alive containers whose worker died.

## 13. Docker Container Pool

`backend/tasks/pool/pool_manager.py` owns `resolve_image_runtime`, `provision_new_container`, `acquire_container`, `release_container`, and `PoolSuspendedError`. `backend/tasks/pool/pool_daemon.py` owns seeding/reconciliation/scaling and runs separately.

Provisioning inspects the Docker image's `io.patchwork.runtime` label (`python`/`node`). For older unlabeled images it matches an exact saved definition tag, then the exact static repository names `patchwork-django`/`patchwork-express` (any explicit tag). It no longer guesses by arbitrary substrings. Unknown unlabeled images and invalid labels fail provisioning with a descriptive ValueError; add reliable metadata rather than guessing. The daemon therefore also needs access to the same legacy definition storage when labels are absent. Existing containers are not recreated or migrated automatically.

- `seed_default_pools()` derives records from comma-separated `SUPPORTED_IMAGES` (defaults `patchwork-django:latest,patchwork-express:latest`). Names strip the colon suffix and replace `/` with `-`, producing `patchwork-django` and `patchwork-express` for defaults. Missing records initialize active/max 10/is_default; existing records keep scale/status. Seeding occurs on daemon startup and admin pool reads/actions, so some GETs can write Redis.
- Custom pool creation rejects duplicate name/tag, verifies a local Docker image exists, validates name characters and max 0..10, then stores Redis config. Available-image listing is advisory: create accepts any local image tag, not just generated/default images.
- `TARGET_BUFFER=3`, `MAX_POOL_SIZE=10`, `CHECK_INTERVAL=2` in daemon. Scale-up targets `min(3,max_containers)` idle and spawns at most `max_containers - total`. The 10 limit is enforced by API schemas/default records; daemon uses stored max and does not clamp it to MAX_POOL_SIZE.
- Provision names replace `:` and `/` in tag with `_` and append an eight-hex UUID suffix. Runs `sh -c 'tail -f /dev/null'` detached, then adds the returned name to idle. No Docker labels identify pool membership.
- Scale-down reaps only idle entries, claiming them with `SPOP`. First drains excess over ceiling; then trims excess idle above min(3,max) when no work is busy, or that buffer plus five when busy. Busy containers can keep total above a lowered ceiling until release. There is no idle age timer.
- Suspend saves state only; daemon uses an effective max zero to kill idle containers on subsequent ticks and stops provisioning. Busy work drains after release. Acquire checks suspension before and during wait. `max=0` alone does not trigger the suspended error; acquisition waits/times out.
- Acquire's successful Redis SMOVE is the exclusive ownership boundary: two simultaneous workers sampling the same idle name cannot both claim it through that path. Release only moves an existing busy member; force-deleted entries are not recreated by release.
- `reconcile_orphans` compares Docker running containers matching sanitized tag name prefix against idle/busy sets, kills untracked matches, and removes Redis names not running. Runs for supported defaults at startup, and seen configured tags every ~30 ticks (~60 seconds plus work). It does not health-check applications/workspace, expire alive busy leases, or reset their contents.
- Daemon SIGINT/SIGTERM handler kills **both idle and busy** containers for known default/configured tags and deletes pool membership keys; config hashes remain. Restarting/stopping the daemon can therefore terminate active submissions.
- Scaling uses count snapshots and no distributed daemon lock. Run a single managing daemon per shared Docker/Redis pool unless implementing coordination. Atomic checkout does not make provisioning, pool creation/deletion, or whole-pool admin operations transactional.

Admin container inspection uses up to 10 ThreadPoolExecutor threads, Docker inspect/stats, and `usage - inactive_file` memory accounting. Missing Docker containers are shown as missing; stats failures leave null metrics. Individual idle deletion removes its Redis entry before Docker kill and detects a competing checkout; busy deletion requires force and removes busy membership before kill. Whole-pool deletion disallows default pools and busy snapshots, kills listed idle containers, and deletes config/membership keys; it does not coordinate atomically with new checkout/provisioning.

## 14. Docker Security and Isolation

Confirmed application settings in `provision_new_container`:

| Property | Actual setting and limits of the claim |
|---|---|
| Network | `network_disabled=True` for execution containers; callbacks/build downloads run outside this restriction |
| Memory | Hardcoded `mem_limit='256m'`; request memory value unused; swap policy not explicitly set |
| Processes | Hardcoded `pids_limit=256`; request PID value unused |
| CPU | No CPU quota, cpuset, nano_cpus, or explicit CPU limit |
| Lifetime | Detached, `remove=True` (auto-remove on exit); reuse until killed/reaped; not auto-destroyed per submission |
| User | Static/generated Dockerfiles declare `USER runner`; pool does not enforce a user override for arbitrary local images |
| Python-like branch | `read_only=True`; `/tmp` tmpfs with `exec`; `/workspace` tmpfs `exec,size=64m,uid=1000,gid=1000` |
| Node branch | Runtime label/legacy exact metadata classification; `read_only=False`, only `/tmp` tmpfs with `exec`, writable image workspace to expose baked node_modules and Jest |
| Mounts | Pool code supplies no host bind mounts, volumes, or Docker socket mount to execution containers |
| Privileges/capabilities | No privileged=True, custom capabilities, cap_drop, no-new-privileges, seccomp/AppArmor override, or user namespace policy explicitly set; daemon/runtime defaults apply |
| Timeout/output | No exec-specific termination or output byte limit; RQ timeout is not Docker process cleanup |

Do not call this an airtight sandbox. Non-root applies to repository-built images, not every tag accepted by the pool API. `/tmp` is executable and has no explicit size in code. Node rootfs is writable. Image builders run package installation/lifecycle scripts with build-time network access and elevated build context before switching to runner; execution-container limits do not constrain the build.

API/worker/daemon use Docker SDK access on the host. `backend/Dockerfile` has no non-root USER, and no checked-in deployment specifies Docker socket mounting, daemon authentication, or Docker-group policy. It also uses `COPY . .` with no checked-in Docker ignore file for its backend build context: local `.env`, virtual environments, or runtime definitions can enter the image when present; Git ignore rules do not exclude Docker build files. Docker host access is highly sensitive; do not expose it to submitted code or casually alter image acceptance, shell execution, filenames, callback routing, membership keys, or resource options. Preserve confirmed isolation settings and make changes to these boundaries explicit and tested.

## 15. Database and Data Models

There is **no implemented SQL/SQLite database connection, ORM entity, migration, or relational repository** in the tracked application source. Django in an execution image is tooling for submitted projects, not Patchwork's control-plane database.

| Entity | Actual representation |
|---|---|
| Admin | Environment username/bcrypt hash; in-memory session-token -> expiry dictionary; no users table |
| Execution client | Anonymous dictionary or prefix-based API-key stub; no clients/API keys table |
| Submission/job | JSON request serialized into RQ with UUID ID; owner/reservation Redis strings; result dictionary in RQ |
| Test results | Exit code and merged output in result; no individual test-case entities/counts |
| Image definition | JSON fields `name`, `runtime`, `dependencies:[{name,version}]`, `status`, `image_tag`, `build_log`, `created_at`, `updated_at`, derived next-build `testing`, optional successful-build `built_testing` |
| Pool definition | Redis hash `name`, `image_tag`, `max_containers`, `is_default`, `status`, `created_at`, `updated_at`; formatting converts integer/bool fields |
| Pool metrics/container | Derived Redis cardinalities and Docker inspect/stats, emitted as `PoolOut`, `ContainerOut`, `PoolDetailOut` |
| Ticket/challenge | No persistent entity/schema implemented despite `tickets.py` naming |

Image/pool link is a string image tag, not a foreign key. Deleting/rebuilding a definition does not cascade to pools. Image definition timestamps are UTC ISO strings; pool hash values are Redis strings. There is no general submission/history retention independent of RQ.

## 16. Development Environment Setup

The following commands are derived from manifests/entry points; run setup/builds only in an authorized development environment. Linux is the user-reported deployment platform; implementation/testing took place in a Windows checkout. No exact host Python version policy is checked in; backend Docker specifies Python 3.11, while local environment artifacts are not a deployment contract.

From repository root, Linux example:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

PowerShell equivalent activation after creating the venv: `backend/.venv/Scripts/Activate.ps1` (or `.\.venv\Scripts\Activate.ps1` from backend). Existing manual guides also refer to a `.backend` venv name; neither name is required by application code. Use the interpreter belonging to the intended environment.

From repository root in a separate terminal:

```bash
cd frontend
npm ci
```

Use Node matching the locked Vite engine range. Both frontend and static Express lockfiles are checked in. Do not regenerate them unnecessarily.

For admin setup, `python hash_password.py` from backend prompts twice using getpass and prints a bcrypt hash. Keep the result private and configure environment variables without committing credentials. This helper is interactive setup, not server startup. `backend/.env` exists locally but is ignored; no secret values are recorded here and no checked-in `.env.example` was found.

## 17. Running the Project

Run each long-lived component in its own terminal/service. Start infrastructure before API/worker imports, and prebuild runtime images before pool provisioning.

| Component | Working directory | Source-backed command/configuration |
|---|---|---|
| API development | `backend/` | `python -m uvicorn main:app --reload --port 8000` (manual guides) |
| API container command | `backend/` build context | Dockerfile runs `uvicorn main:app --host 0.0.0.0 --port 8000` |
| RQ worker | `backend/` | `python worker/run_worker.py` |
| Pool daemon | `backend/` | `python tasks/pool/pool_daemon.py`; script adjusts sys.path for config/storage/pool_manager |
| Frontend development | `frontend/` | `npm run dev`; optional explicit port: `npm run dev -- --port 5173` |
| Frontend production assets | `frontend/` | `npm run build` -> Vite dist; build alone provides no backend proxy |
| Frontend lint/preview | `frontend/` | `npm run lint` / `npm run preview`; preview is a separate command, not the documented deployment stack |
| Focused frontend tests | `frontend/` | `npm test` (Node test runner and existing Vite/React libraries) |
| Redis | External Docker infrastructure | Code connects to configured host port 6379; no checked-in Redis startup script, image version, volume, or persistence policy |

For a **new isolated local setup only**, a parameterized Redis launch template is:

```bash
# Set REDIS_IMAGE to your approved Redis image:tag first.
# This is a template, not a recovered production command or persistence policy.
docker run -d --name patchwork-dev-redis -p 127.0.0.1:6379:6379 "$REDIS_IMAGE"
```

Do not run it on an existing deployment to recreate/replace its Redis service. The environment variable in this template is a shell parameter, not an application setting.

Static image build commands, from repository root:

```bash
docker build -t patchwork-django:latest docker/django
docker build -t patchwork-express:latest docker/express
docker build -t patchwork-backend:local backend
```

The first two tags match default SUPPORTED_IMAGES. Custom builds normally go through the admin workflow rather than these static Dockerfiles. `python worker/build_job.py <image_name>` is also implemented for direct builds, but changes Docker/storage and bypasses the queue guard; do not use against production casually.

## 18. Environment Variables

| Name | Default/source | Usage |
|---|---|---|
| `AUTH_MODE` | `none`; `backend/config/settings.py` | Only `none` or `api_key`; execution-client dependency, not admin authentication |
| `REDIS_HOST` | `localhost`; Settings | Used by all application Redis connections; port fixed 6379 |
| `SUPPORTED_IMAGES` | `patchwork-django:latest,patchwork-express:latest`; Settings | Comma-separated default pool tags; not an execute-route allowlist |
| `ADMIN_USERNAME` | No login default; env read in admin route | Required with password hash for login; current-admin dependency has fallback label only |
| `ADMIN_PASSWORD_HASH` | No default | Required bcrypt hash; never document its value |
| `ENVIRONMENT` | `development` | Case-insensitive `production` enables Secure admin cookie |
| `PATCHWORK_STORAGE_DIR` | `backend/saved_docker_images` | Plain `os.environ` lookup at storage import; API and worker must share the location |
| Docker SDK environment, e.g. `DOCKER_HOST` | Docker SDK/host configuration | `docker.from_env()`; no repository-specific daemon endpoint configured |

Settings uses `SettingsConfigDict(env_file='.env',extra='ignore')`; the env file is relative to the process working directory. Only `main.py` explicitly calls `load_dotenv()` to populate process environment. Standalone worker/daemon import Settings, which can read the three modeled settings from `.env` but does not populate unrelated `os.environ` reads such as PATCHWORK_STORAGE_DIR. Export that variable consistently in service environments instead of assuming it will be loaded for every entry point. No REDIS_PORT/REDIS_URL, frontend VITE API base, or configurable pool-buffer/CPU option is implemented.

## 19. Coding Conventions

- Backend: snake_case modules/functions, PascalCase Pydantic models/exceptions, type hints on many boundaries, plain dictionaries in storage/tasks. Existing schema filenames include `ticketSchema.py`, `imageSchema.py`, and `poolSchema.py`; avoid unrelated renames.
- Keep route handling, storage, registry lookup, build generation, and pool ownership responsibilities in their existing modules. Reuse validators and services; do not duplicate package resolution, Docker options, or membership key logic.
- Prefer existing `HTTPException(detail=...)` patterns and typed response models; preserve status codes/field names. Distinguish command exit failure, application error dictionaries, and RQ exceptions rather than silently changing meanings.
- Use existing Settings fields or explicit documented environment reads; do not add hidden hardcoded deployment paths. Preserve API/worker shared storage semantics and atomic JSON writes.
- Frontend: PascalCase JSX components, function components/hooks, camelCase handlers, local state/context, relative API helpers, CSS classes plus some inline styles. Keep URI encoding for names/scoped packages and polling effect cleanup. Respect `frontend/.oxlintrc.json` React hooks rules.
- Use async HTTPX for package metadata as currently implemented; Docker/RQ/storage calls are predominantly sync. Do not label blocking calls fire-and-forget or assume async routes make them nonblocking.
- Runtime packages and control-plane packages are separate dependency sets. A custom image's dependencies do not install packages into the backend, and static runtime test tools do not imply custom image test tools.
- Keep changes focused, avoid unnecessary dependencies, preserve backward compatibility, and explicitly explain API changes. Add/update relevant tests when changing functionality, using isolated services/storage.

## 20. Testing Guidelines

**Do not run the existing scripts against a shared or production environment by default.** This is based on their actual implementation:

| File/command (from backend) | Effect and constraint |
|---|---|
| `python test/test_image_defs.py` | `run_tests()` recursively deletes the entire imported STORAGE_DIR before creating test data. Set PATCHWORK_STORAGE_DIR to a disposable directory **before import** and verify it resolves there; never use production/tracked definitions |
| `python test/test_admin_images_api.py` | Sends login/POST/DELETE to hardcoded loopback port 8000 and changes live definitions; embeds example credential assumptions. Needs a disposable API and deliberate credential handling; examples are not real defaults |
| `python test/test_tar.py` | Creates an Alpine Docker container and force-removes it; not a read-only smoke test |
| `docs/testing/module7_async_build.md` | Build/restart/timeout/failure procedures; includes stopping Docker and source edits; apply only selectively in a disposable environment |
| `docs/testing/module9_admin_images_ui.md` | Manual image UI/dependency/preview/build/auth workflows |
| `docs/testing/module10_admin_pools.md` | Manual pool caps/scaling/draining/deletion/corruption scenarios |
| `docs/testing/module11_pool_containers.md` | Manual inspection, forced deletion, missing/paused containers and polling |
| `docs/testing/module12_pool_suspend.md` | Manual suspend/activate/restart/acquisition/webhook scenarios |

Safe focused commands: from backend, `python -B -m unittest discover -s test -p test_testing_images.py -v`; from frontend, `npm test`, `npm run lint`, and `npm run build`. These checks were executed successfully for custom-image testing support (lint reports warnings in pre-existing code). The unittest suite uses disposable storage and mocked Docker/RQ; in-process ASGI TestClient uses no live API. Windows asyncio can require sandbox permission for an internal loopback socket. No Docker image build/container operation or deployment service action was performed. Do not blindly discover/invoke the older manual scripts. See `docs/testing/custom_image_testing.md` for coverage and remaining runtime verification.

## 21. Deployment Information

User-provided deployment context: Linux host, systemd-managed FastAPI, RQ worker, pool daemon and Vite frontend, Redis inside Docker, plus Docker execution containers. Expected frontend/backend/Redis ports are 5173/8000/6379. These are deployment context, not proof of active bindings or permission to change services.

No systemd `.service` files, service names, ExecStart/WorkingDirectory/EnvironmentFile values, host installation paths, user/group assignments, restart policies, reverse-proxy/TLS config, Redis launch flags, or Docker socket policy are present in the tracked repository. They could not be verified from this Windows checkout. Do not invent names or run `systemctl restart` based on this document. Obtain actual unit definitions from the deployment owner/host when such work is authorized.

Operational constraints recoverable from source:

- Set WorkingDirectory/environment so backend imports and `.env` resolution agree; use absolute interpreter/script/storage paths in eventual unit files.
- Ensure all processes share Redis and intended Docker host; ensure API/build-worker JSON storage is common and writable.
- A single configured worker serializes both queues. Actual deployment worker count is unknown. Admin sessions cannot transparently span multiple independent API processes.
- Pool daemon stop/restart is destructive to active pooled containers because its shutdown handler kills busy members too.
- Vite proxy targets backend loopback port 8000. Vite dev port is not pinned in config and may choose a free port; admin direct-origin allowlist remains pinned to 5173. Other bindings/origins require deliberate configuration changes.
- Production frontend static serving needs a same-origin admin API proxy and SPA fallback; neither is configured here. Secure cookies require HTTPS when ENVIRONMENT=production.
- Backend Dockerfile alone does not provide Redis, Docker daemon access, workers, persistent JSON storage, or pool orchestration; no full-stack deploy command is checked in.

### Existing documentation contradictions

Use source over historical manual instructions:

- `docs/testing/module7_async_build.md` says AUTH_MODE=none opens admin endpoints; source always requires admin sessions. Its example X-Client-ID header has no effect on verify_client.
- That guide/storage comments claim repository-root saved_docker_images; actual path construction ends in backend/saved_docker_images.
- That guide suggests fork-based Worker alone provides cross-queue concurrency; one worker still processes one job at a time. Actual entry point remains SimpleWorker.
- That guide and `worker/build_job.py` comments call RQ JobTimeoutException a BaseException subclass in contrast to Exception. Inspected local RQ 2.10.0 defines BaseTimeoutException(Exception), then JobTimeoutException(BaseTimeoutException). Broad catch still includes it, but the stated rationale is inaccurate.
- Pool guides use historical absolute Windows paths/venv names, `default-django` aliases, and cookie `session`. Actual default names are derived from tags and actual cookie is admin_session. Module 11 calls the worker Celery; implementation is RQ.
- Module 9 describes 2.5-second image-detail polling; actual ImageDetail interval is two seconds (image list uses 2.5). Login view is conditional rather than a redirect to `/login`.

## 22. Important Architectural Constraints

1. Keep execution-client authentication and admin-cookie authentication distinct; neither is a database-backed user system today.
2. Preserve atomic idle->busy checkout. A sampled idle member is not owned until successful SMOVE; do not replace it with separate remove/add operations.
3. Match exact image tags across builder, pool definition, Redis keys, and execution requests. Preserve runtime-label/exact-legacy classification; never reintroduce arbitrary name-substring guesses for filesystem policy.
4. Preserve network disabling, non-root repository images, memory/PID controls, and applicable read-only rootfs. Any security change needs explicit rationale and isolated verification.
5. Treat workspace reuse, shell commands, tar filenames, callback destinations, Docker-host privileges, and build-time package scripts as trust boundaries. Do not describe absent protections as guarantees.
6. Keep deterministic generation/preview aligned with the real build. Static and generated Dockerfiles are separate maintenance surfaces; changing one does not change the other.
7. Preserve shared JSON storage/atomic replacement and Redis key formats unless migrating callers/data deliberately. Atomic file replacement is not a concurrency lock.
8. Do not equate RQ finished with passing tests, assume request limits are enforced, or silently discard result/contract differences.

## 23. Known Issues and Incomplete Implementations

Severity reflects likely impact from source inspection, not a proven exploit or live incident. **Confirmed** means the relevant code path/gap is visible; runtime impact is marked separately where it needs an isolated reproduction.

| Severity / confidence | Finding | Source / implication |
|---|---|---|
| Critical / confirmed gap | No command-level timeout/process reset; execution limits only bound pool wait; dirty container always returned | `backend/tasks/tasks.py`, `backend/tasks/pool/pool_manager.py`: long-running/background processes can outlive a job; RQ interruption does not explicitly kill container execution. Reuse with concurrent leftover processes is a security concern; reproduce impacts only in isolation |
| High / confirmed gap | Filenames are unvalidated paths and full workspace reset is absent | `backend/schema/ticketSchema.py`, `backend/tasks/tasks.py`: tar names and `/workspace/{filename}` cleanup allow traversal-sensitive paths, deletion of image workspace files, cross-submission residues/artifacts. Node rootfs is writable; exact escape/write outcomes depend on tar/user/filesystem |
| High / confirmed gap | Execution API auth is anonymous by default and prefix-only in api_key mode | `backend/dependencies/deps.py`: TODO for persistent key validation; no quota enforcement, identities can be fabricated. All anonymous requests share one owner identity |
| High / confirmed gap | Callback permits worker-host requests to arbitrary HTTP(S) destinations | `backend/schema/ticketSchema.py`, `backend/tasks/tasks.py`: SSRF surface without destination filtering; actual network reachability unverified. No webhook signature/retry/status check |
| High / confirmed build-context risk | Backend image can copy local secrets/environment artifacts | `backend/Dockerfile`: COPY . . and no checked-in backend build-context ignore file; ignored backend/.env or .venv can be included when present. Whether a deployed image contains them was not inspected |
| Medium / requires isolated runtime verification | Python tmpfs still assumes runner uid/gid 1000; arbitrary imported images require reliable runtime metadata | `backend/tasks/pool/pool_manager.py`: generated/runtime-label classification fixes tag-spelling ambiguity, but does not enforce arbitrary image user IDs or guarantee imported-image compatibility |
| High / confirmed lifecycle gap | Worker loss can leave alive busy containers permanently allocated | `backend/tasks/pool/pool_manager.py`, `backend/tasks/pool/pool_daemon.py`: no lease/heartbeat/owner recovery; reconciliation checks running membership, not abandoned jobs. Daemon shutdown instead kills all busy work |
| High / confirmed concurrency gap | Whole-pool delete/provision/config changes lack a shared lock/transaction | `backend/routes/admin_pools.py`, `backend/storage/pool_defs.py`, `backend/tasks/pool/pool_daemon.py`: delete busy snapshot can race checkout; multiple daemons can exceed snapshot-derived caps or reap each other's provisioning. Exact race requires isolated testing |
| High / confirmed lifecycle gap | Idempotency reservation, ownership, and enqueue are separate; results expire sooner | `backend/routes/tickets.py`: duplicate can hit missing owner; enqueue error strands reservation; retry returns queued even when result expired. Local RQ defaults retain success 500 seconds versus keys 172800 seconds |
| High / confirmed race/recovery gap | Image build guard/status changes are not atomic and enqueue failures have no rollback | `backend/routes/admin_images.py`, `backend/storage/image_defs.py`, `backend/worker/build_job.py`: simultaneous triggers may queue twice; hard loss can strand queued/building. Atomic JSON replacement does not prevent lost concurrent edits |
| Medium / confirmed mismatch | Nonzero exit reports completed in poll but failed in callback; timeout enum unused | `backend/routes/tickets.py`, `backend/tasks/tasks.py`, `backend/schema/ticketSchema.py`; command success must be inferred from exit_code |
| Medium / confirmed incomplete feature | base_ref, per-request dependencies, request metadata, memory/PID limit fields unused; grading/report ingestion absent | `backend/schema/ticketSchema.py`, `backend/tasks/tasks.py`; don't promise repository cloning, dynamic installs, requested limits, metadata echo, or test scores |
| Medium / confirmed validation gap | No positive bounds on limits, file/body/output caps, command/tag allowlist | `backend/schema/ticketSchema.py`, `backend/tasks/tasks.py`, `backend/routes/tickets.py`: resource/availability risks; no CPU quota in provisioning |
| Medium / confirmed build-consistency limitation | Dependency edits leave prior success/tag/log; mutable upstream tags/transitive resolutions are not digest-locked; pools aren't migrated | `backend/routes/admin_images.py`, `backend/services/image_build.py`, `backend/worker/build_job.py`: hash now covers all generated context; testing versus built_testing distinguishes testing changes, but old-tag removal can still conflict with pools |
| Medium / confirmed error-handling gap | Container inspection timeout is outside per-future try | `backend/routes/admin_pools.py:get_pool_containers`: as_completed timeout can escape to 500; executor context can wait for pending Docker calls, so 3.5 seconds is not a hard response ceiling |
| Medium / confirmed deployment limitation | Process-local sessions/rate limiter, incomplete cross-origin headers/methods and no readiness checks | `backend/dependencies/auth.py`, `backend/routes/admin.py`, `backend/main.py`: multi-process auth inconsistency; CORS PATCH/API-key failures; health says ok without checking infrastructure |
| Medium / confirmed frontend gap | Network/parse exceptions bypass common error return; silent detail polling hides 404 | `frontend/src/api.js`, `frontend/src/Login.jsx`, `frontend/src/PoolDetail.jsx`: loading flags can remain set; background deleted pool can keep stale data until manual fetch. Guide's automatic 404-state expectation is not met by silent errors |
| High / confirmed test hazard | Legacy tests can destroy image definitions or mutate live services/Docker | `backend/test/test_image_defs.py`, `backend/test/test_admin_images_api.py`, `backend/test/test_tar.py`; use focused isolated test_testing_images.py instead. No full submission/security suite or CI exists |
| Medium / requires host verification | systemd definitions, service count, Docker privileges, Redis persistence/TLS, reverse proxy and active limits unknown | No tracked deployment configs; user-reported Linux setup was not accessed or tested |

These findings are documentation, not fixes. Do not silently remediate unrelated issues while implementing another task.

## 24. Instructions for Future Coding Agents

- Read this file, then inspect the specific source paths before editing; source and explicit user instructions take precedence when facts change.
- Determine requested scope and inspect `git status --short` first. Preserve existing user changes. Do not install packages, change branches, commit, push, or operate services without task authorization.
- Follow the existing boundaries and reuse services/utilities. Avoid duplicated business logic, unnecessary dependencies, broad refactors, or silent API-contract changes.
- When changing execution, trace request schema -> auth/idempotency -> enqueue -> worker -> pool claim -> Docker -> cleanup -> status/webhook. Test failure/cancellation/timeout and reuse paths as well as success.
- When changing custom images, check both generated and static contexts, hash/cache behavior, definition status, tag/pool links, and frontend polling/preview. Use image_testing.py for mandatory pins; keep testing/built_testing semantics and external configuration paths aligned with generation.
- Use disposable Redis/Docker/storage for tests and inspect scripts before executing them. Never run destructive manual-guide scenarios on a live deployment. Report exactly what checks ran and what remains unverified.
- Never commit environment files, credentials, password hashes, session/API tokens, keys, or sensitive build-log contents. Names of required environment variables are sufficient context.
- Do not weaken Docker isolation or limits. Distinguish source-confirmed settings from host-dependent behavior; seek deployment evidence before making security or operational guarantees.
- Update relevant tests/documentation when functionality changes; keep this context accurate and focused. Preserve backward compatibility unless a deliberate, explained change is required.

The initial audit created only this document. The subsequent custom-image testing task authorizes focused application/tests/documentation changes. It does not authorize production service/image/container operations, unrelated execution-pipeline fixes, branch changes, commits, or pushes.
