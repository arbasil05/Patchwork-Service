"""Pool authorization and teardown behavior; Docker and Redis are mocked."""
import unittest
from unittest.mock import Mock, patch
from lifecycle import pool_admin, rpc
from routes import admin_pools
from fastapi import HTTPException


class PoolTests(unittest.TestCase):
    def setUp(self):
        import threading
        self.controller = Mock(ready=True, lock=threading.RLock())
        self.controller.stopping.is_set.return_value = False
        self.pool = {"name": "course", "image_tag": "approved:tag", "status": "active", "max_containers": 2, "is_default": False}
        self.row = {"reservation": "token", "image": "approved:tag", "state": "idle", "name": "patchwork-exec-abc", "docker_id": "a" * 64}
        self.controller.ledger.records.return_value = [self.row]
        self.storage = patch.multiple(pool_admin.pool_defs,
                                      list_pool_defs=Mock(return_value=[self.pool]),
                                      get_pool_def=Mock(return_value=self.pool),
                                      update_pool_def=Mock(return_value=self.pool),
                                      delete_pool_def=Mock())
        self.storage.start()
        self.addCleanup(self.storage.stop)

    def test_counts_include_quarantine_and_never_report_it_free(self):
        self.controller.ledger.records.return_value = [self.row, {**self.row, "state": "quarantined"}]
        result = pool_admin.handle(self.controller, {"action": "get", "name": "course"})["data"]
        self.assertEqual((result["total"], result["free"], result["occupied"], result["quarantined"]), (2, 1, 1, 1))

    def test_delete_failure_suspends_pool_and_preserves_configuration(self):
        self.controller.destroy.return_value = False
        result = pool_admin.handle(self.controller, {"action": "delete", "name": "course"})
        self.assertEqual(result["status"], 503)
        pool_admin.pool_defs.update_pool_def.assert_called_once_with("course", {"status": "suspended"})
        pool_admin.pool_defs.delete_pool_def.assert_not_called()

    def test_pool_deleted_only_after_verified_teardown(self):
        self.controller.destroy.return_value = True
        result = pool_admin.handle(self.controller, {"action": "delete", "name": "course"})
        self.assertTrue(result["ok"])
        self.controller.destroy.assert_called_once_with("token")
        pool_admin.pool_defs.delete_pool_def.assert_called_once_with("course")

    def test_busy_container_requires_force(self):
        self.row["state"] = "busy"
        result = pool_admin.handle(self.controller, {"action": "remove_container", "name": "course", "container_id": "a" * 12})
        self.assertEqual(result["status"], 409)
        self.controller.destroy.assert_not_called()
        self.controller.destroy.return_value = True
        self.assertTrue(pool_admin.handle(self.controller, {"action": "remove_container", "name": "course", "container_id": "a" * 12, "force": True})["ok"])

    def test_ambiguous_container_prefix_cannot_delete_anything(self):
        self.controller.ledger.records.return_value = [self.row, {**self.row, "docker_id": "a" * 63 + "b"}]
        result = pool_admin.handle(self.controller, {"action": "remove_container", "name": "course", "container_id": "a" * 12})
        self.assertEqual(result["status"], 404)
        self.controller.destroy.assert_not_called()

    def test_unready_controller_rejects_admin_mutations(self):
        self.controller.ready = False
        result = pool_admin.handle(self.controller, {"action": "suspend", "name": "course"})
        self.assertEqual(result["status"], 503)
        pool_admin.pool_defs.update_pool_def.assert_not_called()

    def test_worker_roles_cannot_manage_pools(self):
        for role in ("submission", "build"):
            with self.assertRaises(rpc.ProtocolError):
                rpc.validate_request(role, {"operation": "pool", "payload": {"action": "delete", "name": "course"}})
        operation, payload = rpc.validate_request("admin", {"operation": "pool", "payload": {"action": "list"}})
        self.assertEqual(operation, "pool")
        with self.assertRaises(ValueError):
            rpc.validate_request("admin", {"operation": "pool", "payload": {"action": "list", "docker_options": {}}})

    def test_http_adapter_propagates_quarantine_and_unavailability(self):
        with patch.object(admin_pools, "request", return_value={"ok": False, "status": 503, "detail": "quarantined"}):
            with self.assertRaises(HTTPException) as caught:
                admin_pools.delete_pool("course", "admin")
            self.assertEqual(caught.exception.status_code, 503)
        with patch.object(admin_pools, "request", side_effect=ConnectionRefusedError):
            with self.assertRaises(HTTPException) as caught:
                admin_pools.get_all_pools("admin")
            self.assertEqual(caught.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
