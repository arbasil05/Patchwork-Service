# Controller and worker boundary: incremental implementation

Update: execution and admin-pool handlers and a Linux controller entry point now
exist. See execution_lifecycle.md for the current contract. Build handlers and
real deployment/integration verification remain incomplete; the historical
implementation status below describes the earlier transport-only increment.

**Not deployable yet.** The role transport, client adapters and SQLite ledger are
implemented, but execution/build handlers, build supervision, full recovery and
pool/admin integration are not complete. Do not restart a deployment using this
intermediate checkout. A missing controller intentionally causes jobs to fail;
there is no fallback to the old direct-Docker worker behavior.

## Implemented boundaries

- `worker/run_worker.py --role submission` consumes submission_queue only.
- `worker/run_worker.py --role build` consumes image_builds only.
- Worker startup rejects root/non-Linux identities, configured Docker endpoints
  or certificate locations, and access to standard rootful/rootless Docker sockets.
- `tasks/tasks.py` requests execution through the submission client. It has no
  Docker/pool imports, file transfer, arbitrary exec, cleanup or release path.
- `worker/build_job.py` requests a build by saved image-definition name, retaining
  status/log/testing-snapshot persistence. It has no Docker access or generic
  image-removal operation. Automatic old-tag cleanup is intentionally withheld
  until controller-side GC can check active pool/lifecycle references.
- `lifecycle/rpc.py` authorizes Linux SO_PEERCRED identities before dispatch;
  request JSON cannot select or override its role. Submission sockets permit
  execute only. Build sockets permit build and cancel_build only.
- Build requests accept only a validated saved definition name. Caller-supplied
  Dockerfiles, contexts, daemon addresses, tags and resource options are rejected.
- The handler registry is explicit. An unavailable handler fails closed; declaring
  cancel_build in the protocol does not mean cancellation supervision is complete.
- Frames are bounded to 8 MiB. Each socket server has eight concurrent request
  slots and a 15-second input timeout. These are transport limits, not build CPU,
  memory, execution concurrency or runtime deadline enforcement.
- Socket clients require PATCHWORK_CONTROLLER_UID and verify the server's peer
  identity. Socket paths default to /run/patchwork-lifecycle/submission.sock and
  build.sock, overridable via PATCHWORK_SUBMISSION_SOCKET/PATCHWORK_BUILD_SOCKET.

## Deployment requirements (not installed or executed)

Use distinct controller, submission-worker and build-worker Unix UIDs. The
controller startup must call validate_worker_uids and register disjoint handler
sets. The socket directory must be controller-owned and not writable by workers;
workers need traversal permission. Sockets are mode 0600 and owned by their
authorized worker identity; server-side peer authorization remains mandatory.

Neither worker may belong to docker/root-equivalent groups, receive Docker socket
mounts, access alternative daemon sockets/remote credentials, or write controller
code/configuration/ledger state. Enforce this with service identities, filesystem
permissions and network policy. Python startup checks alone cannot prevent an
operator from granting access through an unrecognized endpoint.

Separate future service definitions must use the respective --role argument,
PATCHWORK_CONTROLLER_UID and matching socket path. Controller startup/recovery
must open and validate its ledger before accepting sockets, and must never expose
generic Docker operations. These units are not supplied as runnable examples yet:
the build execution backend and controller handlers are unresolved.

## Remaining build isolation decision

The old services/image_build.py implementation uses Docker images.build with an
HTTP timeout. Killing its client process or closing that HTTP connection is not
verification that daemon-side build work stopped. Merely placing the client in
a limited process does not constrain the daemon's build processes.

Recommended next step: a dedicated disposable BuildKit instance per build in an
independently resource-limited build environment, separate from the submission
Docker daemon. Terminate and verify that whole instance for timeout/cancellation;
keep uncertain instances charged against build concurrency. Transfer successful
images via a controller-managed image export/import path, preserving generated
contexts/tags/testing metadata. Selection of the isolated build environment and
image transfer mechanism needs explicit approval before implementing it.

The existing dynamic context generator remains authoritative. Admin UI creation,
dependency configuration and preview are unchanged. End-to-end build/execution
availability is not claimed until the controller is complete.

## Safe verification

From backend:

```bash
python -B -m unittest discover -s test -p test_controller_boundaries.py -v
python -B -m unittest discover -s test -p test_lifecycle_ledger.py -v
python -B -m unittest discover -s test -p test_testing_images.py -v
```

Authorization tests use in-process dispatch with mocked peers, not real Linux
Unix sockets. Ledger tests use disposable SQLite files; image tests use mocked
Docker/RQ and temporary definition storage. Real peer credentials, service
permissions, build cancellation/resource enforcement, worker-kill recovery and
cross-submission isolation still require a dedicated disposable Linux environment.
