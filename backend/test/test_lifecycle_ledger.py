"""Isolated SQLite tests; never contact Docker, Redis, or a running API."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from lifecycle import ledger


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "ledger.sqlite3"
        # A fixture DB lets transactional semantics run on Windows too. Host
        # mount/Unix permission validation remains mandatory in production and
        # is tested separately; it is not disabled via an application setting.
        connection = sqlite3.connect(self.path)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(ledger.SCHEMA)
        connection.execute("INSERT INTO metadata VALUES (1,'test-identity')")
        connection.commit()
        connection.close()
        original_lstat = Path.lstat

        def private_stat(path):
            result = list(original_lstat(path))
            result[0] &= ~0o077
            return os.stat_result(result)

        storage = patch.object(ledger, "validate_host_storage")
        permission = patch.object(Path, "lstat", private_stat)
        storage.start()
        permission.start()
        self.addCleanup(storage.stop)
        self.addCleanup(permission.stop)
        self.db = ledger.Ledger(str(self.path))

    def fresh(self, suffix="1", capacity=10):
        reservation = self.db.reserve("image:tag", capacity, "container-" + suffix)
        self.db.publish(reservation, "immutable-id-" + suffix)
        return reservation

    def claim(self, attempt="attempt", owner="owner"):
        return self.db.claim("image:tag", attempt, owner, time.time() + 30)

    def test_consumption_is_durable_before_claim_returns(self):
        self.fresh()
        claimed = self.claim()
        reopened = ledger.Ledger(str(self.path))
        row = reopened.records()[0]
        self.assertEqual(row["consumed"], 1)
        self.assertEqual(row["state"], "busy")
        self.assertEqual(row["docker_id"], claimed["docker_id"])
        with self.assertRaises(ledger.LedgerError):
            self.claim("another-attempt")

    def test_concurrent_claim_has_exactly_one_winner(self):
        self.fresh()

        def try_claim(index):
            try:
                return self.claim(str(index))["docker_id"]
            except ledger.LedgerError:
                return None

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(try_claim, range(24)))
        self.assertEqual(sum(value is not None for value in results), 1)

    def test_concurrent_capacity_reservations_are_serialized(self):
        def reserve(index):
            try:
                return self.db.reserve("image:tag", 3, str(index))
            except ledger.LedgerError:
                return None

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(reserve, range(24)))
        self.assertEqual(sum(value is not None for value in results), 3)

    def test_busy_cleaning_and_quarantine_remain_charged(self):
        reservation = self.fresh(capacity=1)
        self.claim()
        for transition in (lambda: None, lambda: self.db.finish(reservation, "owner"), lambda: self.db.quarantine(reservation, "Docker unavailable")):
            transition()
            with self.assertRaises(ledger.LedgerError):
                self.db.reserve("image:tag", 1, "replacement")
        self.db.mark_destroyed(reservation)
        self.assertTrue(self.db.reserve("image:tag", 1, "replacement"))

    def test_crashed_worker_cannot_make_consumed_container_fresh(self):
        reservation = self.fresh()
        self.claim()
        reopened = ledger.Ledger(str(self.path))
        reopened.quarantine(reservation, "worker lost")
        with self.assertRaises(ledger.LedgerError):
            reopened.publish(reservation, "immutable-id-1")
        with self.assertRaises(ledger.LedgerError):
            self.claim("retry")

    def test_sql_cannot_reset_consumption_or_identity(self):
        self.fresh()
        self.claim()
        for sql in ("UPDATE containers SET consumed=0", "UPDATE containers SET state='idle'", "UPDATE containers SET docker_id='replacement'", "UPDATE containers SET attempt='replacement'", "UPDATE containers SET owner='replacement'", "DELETE FROM containers"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                with self.db.transaction() as connection:
                    connection.execute(sql)

    def test_stale_owner_cannot_finish(self):
        reservation = self.fresh()
        self.claim()
        with self.assertRaises(ledger.LedgerError):
            self.db.finish(reservation, "different-owner")
        self.assertEqual(self.db.records()[0]["state"], "busy")

    def test_duplicate_attempt_cannot_consume_a_second_container(self):
        self.fresh("1")
        self.fresh("2")
        self.claim()
        with self.assertRaises(sqlite3.IntegrityError):
            self.claim()
        self.assertEqual(sum(row["consumed"] for row in self.db.records()), 1)

    def test_destroyed_history_is_terminal_and_retained(self):
        reservation = self.fresh()
        self.claim()
        self.db.finish(reservation, "owner")
        self.db.mark_destroyed(reservation)
        self.assertEqual(self.db.records()[0]["consumed"], 1)
        with self.assertRaises(ledger.LedgerError):
            self.db.quarantine(reservation, "late retry")

    def test_missing_ledger_is_not_created(self):
        missing = self.path.parent / "missing.sqlite3"
        with self.assertRaises(FileNotFoundError):
            ledger.Ledger(str(missing))
        self.assertFalse(missing.exists())

    def test_corrupt_ledger_fails_closed(self):
        broken = self.path.parent / "broken.sqlite3"
        broken.write_bytes(b"not a sqlite database")
        with self.assertRaises(sqlite3.DatabaseError):
            ledger.Ledger(str(broken))

    def test_identity_change_fails_closed(self):
        with self.db.transaction() as connection:
            connection.execute("UPDATE metadata SET identity='restored-other-ledger'")
        with self.assertRaises(ledger.LedgerError):
            self.db.records()

    def test_missing_security_trigger_fails_closed(self):
        with self.db.transaction() as connection:
            connection.execute("DROP TRIGGER irreversible_consumption")
        with self.assertRaisesRegex(ledger.LedgerError, "security triggers"):
            ledger.Ledger(str(self.path))

    def test_rollback_does_not_release_capacity(self):
        reservation = self.fresh(capacity=1)
        self.claim()
        self.db.quarantine(reservation, "uncertain")
        with self.assertRaises(RuntimeError):
            with self.db.transaction() as connection:
                connection.execute("UPDATE containers SET state='destroyed'")
                raise RuntimeError("interrupted finalization")
        self.assertEqual(self.db.records()[0]["state"], "quarantined")

    def test_invalid_or_unbounded_deadlines_are_rejected(self):
        self.fresh()
        for deadline in (0, time.time() + 7200, float("inf"), float("nan")):
            with self.assertRaises(ledger.LedgerError):
                self.db.claim("image:tag", "attempt", "owner", deadline)


class HostStorageTests(unittest.TestCase):
    def test_relative_storage_is_rejected(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.validate_host_storage(Path("relative.sqlite3"))

    def test_ephemeral_storage_is_rejected(self):
        info = type("Info", (), {"st_mode": 0o40700, "st_uid": 10})()
        target = Path.cwd() / "state" / "ledger.sqlite3"
        mountinfo = f"1 0 0:1 / {target.anchor.replace(chr(92), '/')} rw - tmpfs tmpfs rw"
        with patch.object(ledger.sys, "platform", "linux"), patch.object(ledger.os, "geteuid", return_value=10, create=True), patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "stat", return_value=info), patch.object(Path, "read_text", return_value=mountinfo):
            with self.assertRaisesRegex(ledger.LedgerError, "persistent local"):
                ledger.validate_host_storage(target)


if __name__ == "__main__":
    unittest.main()
