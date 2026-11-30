# Single-use execution controller: implementation and verification

This is an incremental implementation, not a deployment certification. Submission
execution and pool handlers now exist. Controller-mediated image building is
still unavailable; its build socket intentionally has no handlers. Do not deploy
this checkout as a complete release until build integration and disposable Linux
integration verification are complete.

## Implemented lifecycle

`python -m lifecycle` is the Linux-only entry point. It opens an existing durable
SQLite ledger and holds an exclusive flock in its private persistent directory.
Only after Docker reconciliation succeeds does it serve Unix sockets. Socket peer
UIDs distinguish submission workers, build workers and the API admin adapter.
Workers/API must not have Docker access. The controller needs Docker authority and
permission to assign socket ownership (the current entry point normally requires
root, or narrowly configured ownership capabilities). Socket directory traversal
must be allowed for the three client identities; they must not be able to write
the directory, controller code/configuration or ledger.

The controller owns provisioning, atomic consumption, watchdogs, verified removal,
replenishment and admin pool operations. The standalone legacy pool daemon refuses
startup. Never run another Docker pool manager concurrently. Redis pool definitions
remain configuration; old Redis idle/busy sets no longer determine allocation or
admin counts. No production Redis keys have been changed by this implementation.

Each reservation is recorded before create. The immutable Docker ID is bound
before start. Newly started containers become idle; claim commits consumed=1
before staging/exec. A consumed container can only proceed to teardown/quarantine
and verified destruction. There is no release-to-idle operation.

Containers run from immutable image IDs, as UID/GID 1000, with read-only rootfs,
no network, no capabilities, no-new-privileges, one CPU ceiling, bounded memory and
swap, bounded processes, an init process and no restart policy. Workspace and /tmp
are private 64 MiB tmpfs mounts. No volumes or host directories are attached;
images declaring volumes are rejected. Before execution the controller updates
and inspects the requested memory/swap/PID ceilings. Unsupported/ineffective limits
fail execution. Docker's default seccomp and host AppArmor/SELinux policy must be
enabled and verified by deployment operators.

Defaults are eight total execution containers and two warm idle containers per
pool; CLI flags bound these values. Unresolved reservations count against global
and per-image capacity. These limits do not include Docker daemon/kernel/API
overhead: reserve host RAM/CPU/disk capacity separately.

The controller spawns a trusted Docker helper only after consumption commits.
Student shell commands execute solely inside Docker. Linux parent-death signaling
kills the helper on controller death. The parent bounds staging/startup to 15
seconds, execution to the requested timeout, and artifact collection to five
seconds. It kills the helper before destroying the container. RQ worker failure
does not cancel the controller's ownership or watchdog.

Output is bounded to 1 MiB; safe report reads are bounded to 1 MiB. Tmpfs staging
uses a sandbox-UID tar exec because Docker archive PUT rejects read-only rootfs.
Reports use a bounded tar exec because Docker archive GET does not capture the
workspace tmpfs on the tested Engine. Background writers can race collection;
changing files that cause archive errors are rejected. Reports are not an atomic
or trusted grading snapshot. Processes are paused after collection and removed.
Archive contents are read in memory without
host extraction; links/special files/unexpected names are rejected. Reports remain
untrusted text, not authenticated grades. Missing reports are permitted. Capture
is before teardown because tmpfs disappears on stop. Timeout/output-limit failures
currently return a failure and may omit partial stdout/stderr.

Removal uses force=true against the bound immutable ID and verifies NotFound.
Docker errors/timeouts or a still-present object retain quarantine and capacity.
An ambiguous create with no bound ID remains charged even if name lookup currently
returns NotFound: a delayed create may still complete. Automatic recovery retries
when it becomes visible; otherwise an operator must investigate offline. No
automatic "forget reservation" endpoint exists.

## Recovery and compatibility

The ledger is bound to Docker's daemon ID. A different daemon fails closed.
Startup enumerates managed execution containers (including stopped containers),
rejects unknown/foreign ownership and retires every pre-restart live allocation,
including idle containers. Interrupted submissions are not automatically rerun.
Ledger failure blocks admission. Redis failure blocks configuration-based admission
and provisioning but does not skip known quarantine teardown.

This iteration adds an authority table to the earlier development ledger schema.
Earlier prototype databases fail exact schema validation. No deployed ledger has
been migrated. Do not delete/reinitialize a real ledger to bypass validation:
perform offline recovery, retire all uncertain resources and establish a clean
generation explicitly. Backup/restore rules remain in lifecycle_ledger.md.

Existing unlabeled/static images must be rebuilt with runtime metadata. Node images
must additionally carry workspace-layout=2: dependencies now live under
/opt/patchwork/node, and the fresh workspace receives an image-managed node_modules
link and default package.json. This preserves npm test and normal local imports
without writable shared dependencies. A submitted package.json still takes
precedence. Images are not rebuilt automatically, and existing pool tags are not
rewritten. Rebuild/tag migration must be deliberate at deployment time.

Pool create/read/scale/suspend/activate/delete and container inspection/removal
retain their HTTP routes through a separate authorized admin socket. Suspension
stops new allocations; active jobs finish. Deletion refuses busy jobs, persists
suspension, and removes configuration only after verified destruction. Forced
container deletion requires an unambiguous identity and returns failure on
unverified removal. Counts come from the ledger, including quarantine. Metrics
remain best effort. API configuration mutations and allocation share one controller
lock. Pool metrics can temporarily delay allocation while Docker requests finish.

## Future installation, not performed

Use the existing Linux/Docker server. Create a controller-owned persistent local
directory (0700) and private ledger (0600), plus protected /run socket directory.
Initialize once using `python -m lifecycle --ledger ABSOLUTE_PATH --initialize-ledger`.
Normal startup additionally requires --submission-uid, --build-uid and --admin-uid,
all distinct non-root client identities. --capacity and --warm-target are optional.
Use absolute interpreter paths/WorkingDirectory in service definitions. No runnable
systemd units are installed by this work.

Clients need PATCHWORK_CONTROLLER_UID, and optionally PATCHWORK_SUBMISSION_SOCKET,
PATCHWORK_BUILD_SOCKET or PATCHWORK_ADMIN_SOCKET. Default sockets are under
/run/patchwork-lifecycle. Controller Docker endpoint configuration must remain
stable and protected. Configure systemd Restart=on-failure, KillMode=control-group,
and a shutdown timeout covering active request/helper teardown. The supervisor
must restart promptly: no watchdog runs while the controller is down. Docker
containers have restart=no. No service may silently initialize a missing ledger.

Before deployment, explicitly retire legacy warm containers and disable the old
pool daemon under a planned maintenance procedure. Do not adopt them as fresh.
Reconcile backups/unknown objects offline. Never run global Docker prune or delete
unrelated resources. No live service/container was operated during development.

## Verification and remaining work

Focused tests: test_execution_lifecycle.py, test_pool_lifecycle.py,
test_lifecycle_ledger.py, test_submission_security.py, test_controller_boundaries.py
and test_testing_images.py. They use disposable SQLite and mock Docker/Redis/RQ.
They verify transition/verification failures, watchdog control flow, atomic ownership,
pool authorization, artifact handling and effective-limit checks. They do not prove
Linux namespace isolation, actual background-process death, real Docker archive
behavior on paused tmpfs, real socket peer credentials, or real Redis/RQ atomicity.

Required next: disposable Linux Docker/Redis end-to-end tests (A/B files and report
isolation, detached children/forking, worker/controller kill, resource exhaustion,
concurrent claims and pool replenishment), controller startup/shutdown service tests,
then bounded disposable local build supervision and cancellation/image import.
No VM/cloud infrastructure is required. Build handlers remain fail closed until
implemented; there is no direct-worker Docker fallback.

Latest local verification: the six explicitly selected backend suites passed
102 tests together; frontend tests passed 8 tests; frontend lint exited zero
with 9 existing warnings; frontend production build and git diff --check passed.
Backend TestClient/asyncio checks ran with Windows sandbox escalation for their
internal local socket. No live Redis/Docker/API was used. The remaining Starlette
HTTPX deprecation warning is unrelated to lifecycle behavior.
