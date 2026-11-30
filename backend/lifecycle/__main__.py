"""Linux-only controller entry point. Does not install or start host services."""
import argparse
import logging
import os
from pathlib import Path
import signal
import stat
import sys
import threading

import docker
from lifecycle.controller import Controller
from lifecycle.ledger import Ledger
from lifecycle.rpc import RoleServer, validate_worker_uids


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--initialize-ledger", action="store_true")
    parser.add_argument("--submission-uid", type=int)
    parser.add_argument("--build-uid", type=int)
    parser.add_argument("--admin-uid", type=int)
    parser.add_argument("--socket-directory", default="/run/patchwork-lifecycle")
    parser.add_argument("--capacity", type=int, default=8)
    parser.add_argument("--warm-target", type=int, default=2)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Controller requires Linux")
    import fcntl
    # Lock the persistent authority directory, not a replaceable socket path.
    ledger_path = Path(args.ledger)
    from lifecycle.ledger import validate_host_storage
    validate_host_storage(ledger_path)
    lock_fd = os.open(ledger_path.parent / "controller.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if args.initialize_ledger:
        Ledger.initialize(args.ledger)
        os.close(lock_fd)
        return
    if args.submission_uid is None or args.build_uid is None or args.admin_uid is None:
        parser.error("Explicit worker UIDs required")
    validate_worker_uids(args.submission_uid, args.build_uid, os.geteuid())
    if args.admin_uid <= 0 or args.admin_uid in (args.submission_uid, args.build_uid, os.geteuid()):
        parser.error("API identity must be distinct and non-root")
    directory = Path(args.socket_directory)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        parser.error("Socket directory must be controller-owned and not group/world writable")
    ledger = Ledger(args.ledger)
    client = docker.from_env(timeout=5)
    controller = Controller(ledger, client, args.capacity, args.warm_target)
    servers, threads = [], []
    logging.basicConfig(level=logging.INFO)
    def stop(signum, frame):
        controller.stopping.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        controller.recover()  # no socket is served before reconciliation succeeds
        from storage.pool_defs import seed_default_pools
        from lifecycle.pool_admin import handle
        seed_default_pools()
        for role, uid, handlers in [("submission", args.submission_uid, {"execute": controller.execute}),
                                     ("build", args.build_uid, {}),
                                     ("admin", args.admin_uid, {"pool": lambda payload: handle(controller, payload)})]:
            path = directory / f"{role}.sock"
            if path.exists():
                old = path.lstat()
                if not stat.S_ISSOCK(old.st_mode) or old.st_uid != uid:
                    raise RuntimeError("Unexpected socket-directory entry")
                # Exclusive persistent controller lock is held; stale endpoints
                # cannot belong to another cooperating controller generation.
                path.unlink()
            server = RoleServer(str(path), role, uid, handlers)
            server.daemon_threads = False
            server.block_on_close = True
            servers.append(server)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            threads.append(thread)
        while not controller.stopping.wait(2):
            try:
                controller.maintain()
            except Exception:
                logging.exception("Lifecycle maintenance failed; no uncertain capacity released")
    finally:
        controller.stopping.set()
        for server in servers:
            server.shutdown()
            server.server_close()
        # Request handlers must finish killing helpers before the parent releases
        # its singleton lock. systemd KillMode=control-group is also required.
        for thread in threads:
            thread.join(timeout=5)
        controller.shutdown()
        client.close()
        os.close(lock_fd)


if __name__ == "__main__":
    main()
