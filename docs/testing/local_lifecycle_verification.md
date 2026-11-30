# Local execution lifecycle verification

## Scope and environment

All work ran on the local Windows computer, using its existing Docker Desktop
Linux engine. No connection to the separate Linux server was made. No deployment,
commits, pushes, daemon restarts or system-wide configuration changes occurred.

Environment observed:

- Windows 11; Docker Desktop 4.81.0, Docker Engine 29.6.1, amd64.
- Linux kernel 6.18.58.1-microsoft-standard-WSL2, cgroup v2, overlayfs.
- Docker reports 12 CPUs and 8,165,019,648 bytes of RAM (about 7.6 GiB).
- Persistent test-ledger filesystem reported about 1.02 TB free before checks.
- Redis 7-alpine, private container/network, no published ports, 64 MiB memory
  ceiling, 32 MiB Redis maxmemory. Existing Redis/services were not used.
- Trusted Linux test runner: 384 MiB, one CPU, PID ceiling 128. It alone receives
  Docker socket authority. Student execution containers never receive that socket.
- Dedicated Node execution image, generated solely for these tests; it tests the
  existing controller, not the unavailable image-build controller handler.
- Controller ledger uses a dedicated persistent Docker volume backed by the
  local Linux Docker host; production storage validation was not mocked/bypassed.

The runner refuses remote Docker endpoints and refuses to begin if pre-existing
managed execution containers are found. Resource names are unique per run. Docker
container IDs are recorded at create responses, with controller-restart resources
also recorded from this run's private ledger. Cleanup does not delete discovered
containers based on prefixes or labels.

## Plan executed

Inspect code and local capacity; create dedicated test images, private Redis,
network and ledger; exercise deterministic executions and security boundaries;
fix actual failures; repeat affected tests; run isolated worker/controller failure
scenarios; verify exact resource removal. No uncontrolled fork bombs were used.

## Results

PASS means observed against real local Docker/Linux/Redis unless explicitly
qualified. Mocked unit tests are reported separately.

| Test | Status | Evidence / limits |
|---|---|---|
| stdout, stderr, nonzero exit code | PASS | Exact marker strings and exit 7 captured from real Node execution |
| Report capture and timing | PASS | Exact test-report.json content returned; positive worker timing |
| Destruction verification | PASS | Immutable container ID returns Docker NotFound; ledger terminal consumed record |
| Fresh identities and workspace isolation | PASS | A and B have different Docker IDs; B cannot read A's workspace or /tmp marker |
| Stale report prevention | PASS | A writes report; B observes no report and returns no stale artifact |
| Detached background process with timeout | PASS | Submission launches a detached writer and stays running; deadline expires and its container is removed |
| Non-root, read-only rootfs, no control socket/ledger | PASS | UID check; protected-path write denied; Docker sockets and ledger absent in execution |
| External network denied | PASS | Outbound TCP attempt fails in network=none container |
| CPU/memory/PID kernel configuration | PASS | Read actual cgroup files: cpu.max=100000 100000, memory.max=67108864, pids.max=16 |
| Memory limit under controlled pressure | PASS | Controlled 100 MiB allocation in 64 MiB container terminated with exit 137 |
| Workspace storage limit | PASS | Writes beyond 64 MiB tmpfs fail with ENOSPC |
| Output ceiling | PASS | Output over 1 MiB rejected with the specific output-limit failure; container removed |
| API authentication and path/body validation | PASS | ASGI API rejects missing key (401), traversal (422), oversized body (413) |
| Real Redis/RQ + non-root worker + authorized Unix socket | PASS | Accepted request reaches controller, returns api-ok and cleanup_verified through status API |
| Identical API retry | PASS | Real Redis/RQ returns the same job ID for repeated identical request |
| Worker killed during owned submission | PASS | Test worker killed after allocation; controller independently times out and destroys container |
| Warm replenishment | PASS | One fresh idle replacement appears; consumed identities remain terminal |
| Restart reconciliation | PASS | Recovery retires old warm identities and replenishes with a different ID |
| Controller SIGKILL during actual student execution | PASS | Test waits for node main.js in Docker process listing, kills controller, starts new controller; old ID destroyed, new submission succeeds with another ID |
| Missing/corrupt ledger | PASS | Separate private test ledger paths refused; normal ledger left intact |
| Delete API failure with real container | PASS | Deliberately injected client delete error retains quarantine and prevents reacquisition; restored delete path verifies removal |
| Dedicated Redis stopped | PASS | Existing quarantined teardown continues; new allocation denied; only test Redis stopped/restarted |
| Kernel CPU throttling under sustained load | NOT TESTED | Kernel quota inspected; no throughput or sustained-load measurement |
| PID exhaustion under bounded spawn pressure | NOT TESTED | Actual pids.max inspected; no spawn-pressure test |
| Concurrent real execution claims | NOT TESTED | SQLite concurrency passes unit tests; simultaneous Docker/API executions not exercised |
| Real Docker daemon outage | NOT TESTED | Host Docker never stopped; delete failure was injected in the client |
| Every internal-service destination / host escape | NOT TESTED | No-network/mount/user boundaries checked; no kernel exploitation or host secret probing |
| Python runtime/framework/package compatibility | NOT TESTED | Real execution image in this run is Node; existing image-generation unit tests pass |
| Image-build controller | BLOCKED | Build handlers are still unimplemented; no feature work added here |
| Separate Linux server | NOT TESTED | Excluded by the user's local-only instruction |

Normal execution results are in local-test-results-final/results.json. Recovery
results are in local-test-results-recovery/results.json, with the controller
restart retest in local-test-results-restart/results.json. The earlier restart
probe failure remains in the recovery report; it was retested successfully using
a live socket probe. These local artifacts include environment/resource manifests
and execution IDs. They contain no configured production credentials.

## Failures discovered and fixes

1. **Workspace upload failed in real Docker.** Archive PUT returned HTTP 400:
   container rootfs is marked read-only. Replaced upload with a trusted tar exec
   as UID/GID 1000, streaming only the validated archive into writable tmpfs.
   Read-only root, capability removal and other isolation settings remain intact.
2. **Report was missing through Docker archive GET on tmpfs.** Replaced report
   capture with bounded in-container tar output. The host never extracts it;
   member count, type, path and size are checked, and links/special files rejected.
   Background writers may race this collection. Changing files that cause tar
   errors are rejected; reports remain untrusted and are not an atomic grading
   snapshot. The container is paused after collection, then destroyed.
3. **Worker death produced a BrokenPipe traceback after successful teardown.**
   RPC now tolerates client disconnect while writing the completed response.
4. **Initial test cleanup missed a warm container.** The test initially patched
   a transient Docker container-manager instance. Tracking now records immutable
   IDs at the stable API create response. The leftover was removed only after
   verifying its exact image ID against that run's manifest.
5. **Restart test readiness probe was wrong.** An inode-change requirement timed
   out because inode identity is not a readiness signal. Replaced it with an
   actual socket response; SIGKILL/restart retest passed. No controller recovery
   redesign was necessary.

The initial failures are retained in local-test-results and
local-test-results-2. An early output-limit assertion accepted any error; that
false-positive assertion was corrected to require the expected ValueError before
the successful final run. The initial result is not used as evidence of a pass.

## Files changed for this verification increment

- backend/lifecycle/execution.py: read-only tmpfs staging, bounded report capture,
  controller-side diagnostics.
- backend/lifecycle/rpc.py: tolerate disconnected workers after execution cleanup.
- backend/test/test_execution_lifecycle.py: regression checks for staging exit
  failure and report links/size limits.
- backend/test/local_integration/: opt-in local runner, two test Dockerfiles,
  actual execution/API/recovery checks.
- docs/testing/execution_lifecycle.md, this report and AGENTS.md: actual behavior,
  evidence and limitations.

No image-build, pool or authentication architecture was expanded in this task.

## Regression and cleanup verification

- Six explicitly selected local backend suites: **104 passed**.
- Controller authorization suite repeated after disconnect fix: **16 passed**.
- Frontend: **8 passed**, lint exit zero with 9 existing warnings, build passed.
- git diff --check passed; only existing line-ending notices appeared.
- Final read-only comparison against every recorded test resource manifest:
  **0 recorded resources remain**. Four pre-existing containers remain present.
- Docker base-image layers and ordinary build cache may remain; no global prune
  was used, to avoid interfering with unrelated development work.

## Assessment

**Verified for the tested local scenarios.** The execution path works through
real Docker, Redis/RQ and Unix credentials, and the tested worker/controller and
dependency failures preserve single-use lifecycle safety. This is not an overall
security certification or a claim that the entire product is finished.

Remaining limits include concurrent end-to-end execution, Python image behavior,
all admin UI workflows, sustained CPU/PID stress, real Docker outages, and complete
job/result recovery after worker or controller death. A lost worker's container
is cleaned up, but the test does not prove immediate terminal RQ job status or
recovery of the lost result. Build handlers remain unavailable. Windows-native
controller execution remains intentionally unsupported; local real integration
runs inside the existing Docker Desktop Linux environment.

Re-run locally with backend/test/local_integration/run_local.ps1. It requires
local Docker permission and network access for test image dependencies. Optional
-Group recovery or -Group restart limits the selected scenarios. Its default
output directory is a unique local temporary directory. Do not use these scripts
as a remote-server deployment or as global Docker cleanup tooling.
