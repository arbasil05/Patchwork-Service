# Testing-ready custom execution images

This feature extends the existing admin image builder. It does not change the
static images under `docker/`, `/v1/execute`, RQ submission processing, or grading.

## Generated capabilities

| Runtime | Always included | Conditional integration | Default command |
|---|---|---|---|
| Python | pytest 8.4.1, pytest-json-report 1.5.0 | pytest-django 4.11.1 when Django is an application dependency | `pytest --json-report --json-report-file=/workspace/test-report.json` |
| Node | Jest 29.7.0 in devDependencies | Supertest 6.3.4 when Express is an application dependency | `npm test -- --json --outputFile=/workspace/test-report.json` |

Framework selection follows the existing application dependency list; no new
framework selector is required. Manually adding/removing a currently built-in
package through the dependency API returns 409. Its version is fixed by the
testing policy. Non-testing dependencies continue to use registry search and
version selection. Older manually declared copies remain stored, but generation
deduplicates them and uses the built-in pin. Optional tools explicitly added to
a generic image remain ordinary dependencies until the framework integration
makes them built in.

Python requirements contain both application and testing pins. Node keeps
application packages in dependencies, adds testing packages to devDependencies,
and generates `test: jest --runInBand --config=/opt/patchwork/jest.config.cjs`.
Its Dockerfile uses NODE_ENV=development and `npm install --include=dev
--omit=optional`; no invalid host-generated lockfile or npm ci is used.

Jest 29.7 documents forwarding npm test arguments after `--` and the combination
of `--json` with `--outputFile`. See the [Jest 29.7 CLI reference](https://jestjs.io/docs/29.7/cli#--outputfilefilename).

## Configuration and workspace mounts

Both generated images copy testing.json and their runner configuration to
`/opt/patchwork`, outside Python's `/workspace` tmpfs. Python tools are installed
globally; Node tools remain in its existing writable workspace node_modules.

- Python: pytest.ini sets `testpaths` and `pythonpath` to `/workspace`, cache to
  `/tmp/patchwork-pytest`, and summary option `-ra`. PYTEST_ADDOPTS selects this
  external config and `--rootdir=/workspace`. Tests/conftest.py remain project
  files. A caller needing a project-specific config can supply a later explicit
  `-c` in its test command. Django settings are project-specific: provide
  DJANGO_SETTINGS_MODULE in the shell command or use an explicit project config;
  the builder does not invent a Django project/settings module.
- Node: jest.config.cjs uses `/workspace` as rootDir, Node test environment, and
  `/tmp/patchwork-jest` cache. Standard Jest discovery applies. The generated
  package.json supplies the script; a submission that overwrites that manifest
  must preserve the desired test script or provide its own command.
- Both defaults write `/workspace/test-report.json`. Test failures still exit
  nonzero; empty test suites are not forced to pass. No hidden tests are injected.

## Legacy definitions and build lifecycle

Image API responses expose:

- `testing`: authoritative configuration for the **next** build, derived from
  runtime and current application dependencies.
- `built_testing`: exact testing configuration recorded by a successful build;
  absent/null for legacy images. A failed build keeps the previous snapshot/tag.

Reading older JSON definitions enriches the response without rewriting files,
changing their tags/status, or claiming old Docker images have the new tools.
The detail page shows a legacy/rebuild notice and separates built-in testing
packages from application dependencies. Newly created definitions enable testing
automatically. Removing Django/Express changes the next build's integration, not
the already-built image.

Preview and Docker build use the same `generate_build_context` function. Preview
shows Dockerfile, manifest, runner config, and testing.json. The build writes
those exact UTF-8/LF bytes. Its 12-character SHA-256 content suffix covers runtime
and the entire context: templates/base-image configuration, dependency manifests,
testing pins, configs, and commands. Timestamps, status, logs, and temp paths are
excluded; reordering dependencies is stable. Upstream mutable tag contents and
transitive dependency changes are not separately digest-locked.

RQ queues/statuses/logging/cleanup are unchanged. Only explicit successful builds
record the new testing snapshot and tag. No pools are created/migrated. Existing
old-tag cleanup remains non-forced and can fail while a pool references that tag;
operators must manage pool changes deliberately in an authorized environment.

## Runtime classification and isolation

Generated Dockerfiles label `io.patchwork.runtime=python` or `node`. Pool
provisioning inspects this metadata before choosing filesystem options. Legacy
fallbacks use exact saved definition image_tag/runtime, then exact static
repository names patchwork-django/patchwork-express. A custom Node image called
`mango` therefore retains node_modules without relying on its name. Python names
containing `node` remain read-only with workspace tmpfs.

Unknown unlabeled images or invalid runtime labels are rejected during
provisioning rather than guessed. An existing imported image without a saved
definition needs a reliable runtime label. Share PATCHWORK_STORAGE_DIR with the
pool daemon if relying on the legacy definition fallback. No existing pools or
containers are automatically recreated.

Network disabling, 256m memory, 256 PID cap, non-root generated images, Python
read-only rootfs/workspace tmpfs, and the existing Node writable workspace policy
are preserved. No new host mount or privilege is introduced.

## Safe automated checks

From backend with the existing backend environment:

```bash
python -B -m unittest discover -s test -p test_testing_images.py -v
```

The exact pattern is intentional. Do not run the three older manual scripts or
broad discovery against live resources. The suite patches Docker before importing
the pool, uses disposable JSON storage, mocks image builds and registry calls,
replaces the RQ queue, and uses an in-process FastAPI TestClient. No running API,
Redis, or Docker daemon is used. On Windows, asyncio's internal loopback socket
may require permission outside a restricted sandbox; that socket is not a request
to the deployed API.

Coverage includes generic/Django Python, generic/Express Node, canonical duplicate
handling, retained application dependencies, required scripts/dev installation,
external config paths, complete preview/build byte parity, deterministic and
input-sensitive hashing, legacy read compatibility, API guards/workflows,
successful/failed build snapshots, and runtime classification/isolation options.

From frontend after installing its locked development dependencies:

```bash
npm test
npm run lint
npm run build
```

UI tests use Node's built-in test runner, existing Vite JSX compilation, and React
server rendering. They check testing details, conditional tools, legacy/rebuild
messages, absent built-in removal buttons, retained application removal controls,
all preview files/escaping, and existing API helper contracts with mocked fetch.
No browser, frontend server, or additional test package is required.

Verification for this implementation: 23 backend tests passed; 8 frontend tests
passed; lint exited successfully with warnings in existing files; frontend
production build passed. Starlette emits a pre-existing HTTPX TestClient
deprecation warning. No live Docker builds or container execution were performed;
actual Linux image/runtime smoke testing remains for an authorized disposable
Docker environment.

## Intentionally deferred

The caller still supplies test_command to `/v1/execute`; metadata does not choose
it automatically. Report retrieval/parsing, scores, trusted hidden tests,
timeouts/process termination, workspace recovery, webhook architecture, and
submission persistence remain unchanged. Generated report files may persist in
reused workspaces because the worker only removes submitted filenames. These are
execution-pipeline tasks, not guarantees of this image-generation feature.
