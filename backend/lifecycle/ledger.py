"""Durable single-use ownership ledger. No Redis or Docker dependencies.

Creation is an explicit administrative operation; opening never creates a DB.
Only the future host controller may own this directory or call these methods.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time
import uuid


class LedgerError(RuntimeError):
    pass


def validate_host_storage(path: Path) -> None:
    """Fail closed on unverified storage; target a private Linux local filesystem."""
    if not path.is_absolute() or sys.platform != "linux":
        raise LedgerError("Ledger requires an absolute path on a Linux host")
    for parent in (path.parent, *path.parent.parents):
        if parent.is_symlink():
            raise LedgerError("Ledger path must not traverse symlinks")
    info = path.parent.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise LedgerError("Ledger directory must be owned by controller and mode 0700")
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        mount = Path(left.split()[4].replace("\\040", " ").replace("\\134", "\\"))
        if path.is_relative_to(mount):
            mounts.append((len(str(mount)), right.split()[0]))
    if not mounts or max(mounts)[1] not in {"ext4", "xfs", "btrfs", "zfs"}:
        raise LedgerError("Ledger storage must be a verified persistent local filesystem")


SCHEMA = """
CREATE TABLE metadata(version INTEGER NOT NULL CHECK(version=1), identity TEXT NOT NULL);
CREATE TABLE authority(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE containers(
    reservation TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    docker_id TEXT UNIQUE,
    image TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('provisioning','idle','busy','cleaning','quarantined','destroyed')),
    consumed INTEGER NOT NULL DEFAULT 0 CHECK(consumed IN (0,1)),
    attempt TEXT UNIQUE,
    owner TEXT,
    deadline REAL,
    updated REAL NOT NULL,
    error TEXT,
    CHECK(state != 'idle' OR (consumed=0 AND docker_id IS NOT NULL)),
    CHECK(state != 'busy' OR (consumed=1 AND attempt IS NOT NULL AND owner IS NOT NULL AND deadline IS NOT NULL))
);
CREATE TRIGGER irreversible_consumption BEFORE UPDATE ON containers
WHEN (OLD.consumed=1 AND NEW.consumed!=1)
 OR (OLD.state!='provisioning' AND NEW.state='idle')
 OR (OLD.docker_id IS NOT NULL AND NEW.docker_id IS NOT OLD.docker_id)
 OR (OLD.attempt IS NOT NULL AND NEW.attempt IS NOT OLD.attempt)
 OR (OLD.owner IS NOT NULL AND NEW.owner IS NOT OLD.owner)
 OR (OLD.deadline IS NOT NULL AND NEW.deadline IS NOT OLD.deadline)
 OR (OLD.state='destroyed')
BEGIN SELECT RAISE(ABORT,'irreversible lifecycle transition'); END;
CREATE TRIGGER keep_history BEFORE DELETE ON containers
BEGIN SELECT RAISE(ABORT,'lifecycle history cannot be deleted'); END;
"""


class Ledger:
    @staticmethod
    def initialize(path: str) -> None:
        target = Path(path)
        validate_host_storage(target)
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        # A partial initialization is deliberately left unusable, never repaired
        # by opening or silently replaced. An operator must investigate it.
        connection = sqlite3.connect(target)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.executescript("BEGIN IMMEDIATE;" + SCHEMA)
            connection.execute("INSERT INTO metadata VALUES (1,?)", (uuid.uuid4().hex,))
            connection.commit()
        finally:
            connection.close()
        directory = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def __init__(self, path: str):
        self.path = Path(path)
        validate_host_storage(self.path)
        info = self.path.lstat()  # missing file must fail; never create implicitly
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise LedgerError("Ledger must be a private regular file")
        if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            raise LedgerError("Ledger owner mismatch")
        self.file_identity = (info.st_dev, info.st_ino)
        with self.transaction() as connection:
            if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise LedgerError("Ledger integrity check failed")
            reference = sqlite3.connect(":memory:")
            try:
                reference.executescript(SCHEMA)
                schema_query = "SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
                if connection.execute(schema_query).fetchall() != reference.execute(schema_query).fetchall():
                    raise LedgerError("Ledger schema or security triggers inconsistent")
            finally:
                reference.close()
            rows = connection.execute("SELECT version,identity FROM metadata").fetchall()
            if len(rows) != 1 or rows[0][0] != 1:
                raise LedgerError("Unknown or inconsistent ledger version")
            self.identity = rows[0][1]

    @contextmanager
    def transaction(self):
        info = self.path.lstat()
        if (info.st_dev, info.st_ino) != self.file_identity:
            raise LedgerError("Ledger file replaced while running")
        connection = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise LedgerError("Ledger WAL durability configuration missing")
            connection.execute("BEGIN IMMEDIATE")
            if hasattr(self, "identity"):
                if connection.execute("SELECT identity FROM metadata").fetchall() != [(self.identity,)]:
                    raise LedgerError("Ledger identity changed")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def bind_daemon(self, daemon_id: str) -> None:
        if not daemon_id:
            raise LedgerError("Docker daemon identity unavailable")
        with self.transaction() as connection:
            row = connection.execute("SELECT value FROM authority WHERE key='docker_id'").fetchone()
            if row and row[0] != daemon_id:
                raise LedgerError("Docker daemon changed; offline recovery required")
            connection.execute("INSERT OR IGNORE INTO authority VALUES ('docker_id',?)", (daemon_id,))

    def reserve(self, image: str, capacity: int, name: str, global_capacity: int = 32) -> str:
        if not image or not name or capacity < 1:
            raise LedgerError("Invalid reservation")
        token = uuid.uuid4().hex
        with self.transaction() as connection:
            total = connection.execute("SELECT count(*) FROM containers WHERE state!='destroyed'").fetchone()[0]
            if total >= global_capacity:
                raise LedgerError("Host capacity exhausted, including uncertain containers")
            count = connection.execute("SELECT count(*) FROM containers WHERE image=? AND state!='destroyed'", (image,)).fetchone()[0]
            if count >= capacity:
                raise LedgerError("Capacity exhausted, including uncertain containers")
            connection.execute("INSERT INTO containers(reservation,name,image,state,updated) VALUES (?,?,?,'provisioning',?)", (token, name, image, time.time()))
        return token

    def bind_container(self, reservation: str, docker_id: str) -> None:
        if not docker_id:
            raise LedgerError("Missing Docker identity")
        with self.transaction() as connection:
            result = connection.execute("UPDATE containers SET docker_id=?,updated=? WHERE reservation=? AND docker_id IS NULL AND state IN ('provisioning','quarantined')", (docker_id, time.time(), reservation))
            if result.rowcount != 1:
                raise LedgerError("Container binding unavailable")

    def publish(self, reservation: str, docker_id: str) -> None:
        if not docker_id:
            raise LedgerError("Missing immutable Docker ID")
        with self.transaction() as connection:
            result = connection.execute("UPDATE containers SET docker_id=?,state='idle',updated=? WHERE reservation=? AND state='provisioning' AND consumed=0", (docker_id, time.time(), reservation))
            if result.rowcount != 1:
                raise LedgerError("Only fresh provisioning may become idle")

    def claim(self, image: str, attempt: str, owner: str, deadline: float) -> dict:
        if not attempt or not owner or not time.time() < deadline <= time.time() + 3600:
            raise LedgerError("Invalid ownership or hard deadline")
        with self.transaction() as connection:
            row = connection.execute("SELECT reservation,docker_id FROM containers WHERE image=? AND state='idle' AND consumed=0 ORDER BY updated LIMIT 1", (image,)).fetchone()
            if not row:
                raise LedgerError("No verified fresh container")
            connection.execute("UPDATE containers SET state='busy',consumed=1,attempt=?,owner=?,deadline=?,updated=? WHERE reservation=?", (attempt, owner, deadline, time.time(), row[0]))
        # Commit with synchronous=FULL completes before caller can execute code.
        return {"reservation": row[0], "docker_id": row[1], "attempt": attempt, "owner": owner, "deadline": deadline}

    def finish(self, reservation: str, owner: str) -> None:
        with self.transaction() as connection:
            result = connection.execute("UPDATE containers SET state='cleaning',updated=? WHERE reservation=? AND owner=? AND state='busy'", (time.time(), reservation, owner))
            if result.rowcount != 1:
                raise LedgerError("Stale or invalid execution owner")

    def quarantine(self, reservation: str, error: str) -> None:
        with self.transaction() as connection:
            result = connection.execute("UPDATE containers SET state='quarantined',error=?,updated=? WHERE reservation=? AND state!='destroyed'", (error, time.time(), reservation))
            if result.rowcount != 1:
                raise LedgerError("Unknown or terminal allocation")

    def mark_destroyed(self, reservation: str) -> None:
        """Controller-only: call after verified Docker/resource absence, never on timeout."""
        with self.transaction() as connection:
            result = connection.execute("UPDATE containers SET state='destroyed',updated=? WHERE reservation=? AND state IN ('cleaning','quarantined')", (time.time(), reservation))
            if result.rowcount != 1:
                raise LedgerError("Destruction requires a prior teardown state")

    def records(self) -> list[dict]:
        with self.transaction() as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute("SELECT * FROM containers")]
