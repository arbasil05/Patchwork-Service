# Lifecycle ledger implementation status

Update: the ledger is now connected to the controller execution/pool code; see
execution_lifecycle.md. It also binds Docker daemon identity through an authority
table. Older prototype schemas fail validation and require explicit offline
recovery, never automatic replacement. The description below predates integration.

The ledger core in `backend/lifecycle/ledger.py` is implemented and tested in
isolation. It is **not connected to the running worker or pool** yet. This file
does not claim that the execution sandbox has already become single-use.

The controller must own an absolute path such as
`/var/lib/patchwork-lifecycle/ledger.sqlite3` on persistent local host storage.
The parent directory must exist, be controller-owned, and have mode 0700; the
database must be a private regular file (0600). Mount validation accepts ext4,
xfs, btrfs or zfs and rejects tmpfs, overlay and unverified filesystem types.
This cannot prove the physical disk's durability; operators must verify storage,
power-loss guarantees and mount persistence. No container or worker may mount or
write this directory. Linux host checks cannot be certified by Windows tests.

Initialization is explicit and exclusive. Opening a missing, corrupt or invalid
database never creates or repairs it. Transactions use BEGIN IMMEDIATE,
WAL journaling and synchronous=FULL. Capacity reservations include every state
except destroyed. Claim commits irreversible consumption, ownership and a hard
deadline before returning to its caller. SQL constraints/triggers prevent
clearing consumption, changing a bound identity/owner, republishing used
containers, modifying destroyed history or deleting allocation history.

The controller integration must verify Docker/resource absence before calling
mark_destroyed. The ledger alone cannot verify Docker, detect a coherent old
backup restored in place, enforce socket authorization, or terminate processes.
These are controller responsibilities, not assurances provided by SQLite.

Backups must use SQLite's consistent backup facilities or a controlled shutdown;
do not copy only the main file while WAL is active. Restoration must be an
explicit offline recovery: disable scheduling, reconcile and retire all uncertain
managed Docker objects, and establish a new controller generation before accepting
work. A restored database's idle records are not proof that live containers are
fresh. Never automatically initialize a replacement ledger after data loss.

Safe tests from backend:

```bash
python -B -m unittest discover -s test -p test_lifecycle_ledger.py -v
```

They use disposable databases. Windows tests model Unix private-file attributes
and bypass host-mount validation only within test mocks; production exposes no
configuration switch disabling those checks. No Docker/Redis/API is contacted.

Controller installation, runtime recovery and full isolation tests are pending
integration. Worker startup now separates submission_queue and image_builds by
explicit role; job adapters use the new peer-authorized controller client with
no direct-Docker fallback. Transport and ledger alone are not a runnable sandbox.
See controller_worker_boundary.md for implemented checks and the outstanding
builder isolation decision.
