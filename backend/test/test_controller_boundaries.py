"""Authorization and worker tests; no sockets, Docker or Redis connections."""
import ast
import io
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from lifecycle import client, rpc
from tasks import tasks
from worker.run_worker import queue_for_role, check_worker_identity


class AuthorizationTests(unittest.TestCase):
    def test_worker_roles_require_distinct_non_root_identities(self):
        rpc.validate_worker_uids(1001, 1002, 1003)
        for values in [(1001, 1001, 1003), (0, 1002, 1003), (1001, 1002, 1001)]:
            with self.assertRaises(rpc.ProtocolError):
                rpc.validate_worker_uids(*values)

    def test_build_cannot_execute_and_submission_cannot_build(self):
        handler = Mock()
        for role, operation in [("submission", "build"), ("submission", "cancel_build"), ("build", "execute"), ("build", "containers.remove"), ("submission", "exec")]:
            with self.subTest(role=role, operation=operation), self.assertRaises(rpc.ProtocolError):
                rpc.dispatch(role, 1001, 1001, {"operation": operation, "payload": {}}, {operation: handler})
        handler.assert_not_called()

    def test_peer_uid_is_checked_before_dispatch(self):
        handler = Mock()
        with self.assertRaises(rpc.ProtocolError):
            rpc.dispatch("build", 1001, 1002, {"operation": "build", "payload": {"name": "safe"}}, {"build": handler})
        handler.assert_not_called()

    def test_build_only_accepts_saved_definition_name(self):
        for payload in [{"name": "../escape"}, {"name": "safe", "dockerfile": "FROM evil"}, {"name": "safe", "docker_host": "tcp://evil"}, {"name": "safe", "limits": {}}, {"name": 4}]:
            with self.subTest(payload=payload), self.assertRaises(rpc.ProtocolError):
                rpc.validate_request("build", {"operation": "build", "payload": payload})

    def test_authorized_build_dispatch(self):
        handler = Mock(return_value={"success": True})
        result = rpc.dispatch("build", 1001, 1001, {"operation": "build", "payload": {"name": "safe"}}, {"build": handler})
        self.assertTrue(result["success"])
        handler.assert_called_once_with({"name": "safe"})

    def test_roles_cannot_be_selected_in_request(self):
        with self.assertRaises(rpc.ProtocolError):
            rpc.validate_request("submission", {"role": "build", "operation": "build", "payload": {"name": "safe"}})

    def test_unavailable_handler_fails_closed(self):
        with self.assertRaises(rpc.ProtocolError):
            rpc.dispatch("build", 1001, 1001, {"operation": "build", "payload": {"name": "safe"}}, {})

    def test_frames_are_bounded(self):
        with self.assertRaises(rpc.ProtocolError):
            rpc.read_frame(io.BytesIO(b"x" * (rpc.MAX_FRAME + 1)))
        with self.assertRaises(rpc.ProtocolError):
            rpc.read_frame(io.BytesIO(b"{}"))

    def test_cancel_only_accepts_build_identifier(self):
        rpc.validate_request("build", {"operation": "cancel_build", "payload": {"build_id": "a" * 32}})
        with self.assertRaises(rpc.ProtocolError):
            rpc.validate_request("build", {"operation": "cancel_build", "payload": {"build_id": "container-name"}})


class WorkerTests(unittest.TestCase):
    def test_workers_consume_separate_queues(self):
        self.assertEqual(queue_for_role("submission"), "submission_queue")
        self.assertEqual(queue_for_role("build"), "image_builds")
        with self.assertRaises(KeyError):
            queue_for_role("combined")

    def test_root_worker_is_rejected(self):
        with patch("worker.run_worker.os.geteuid", return_value=0, create=True):
            with self.assertRaises(RuntimeError):
                check_worker_identity()

    def test_docker_access_is_rejected(self):
        with patch("worker.run_worker.os.geteuid", return_value=1001, create=True), patch("worker.run_worker.os.access", return_value=True):
            with self.assertRaises(RuntimeError):
                check_worker_identity()

    def test_worker_modules_have_no_docker_or_pool_import(self):
        root = Path(__file__).resolve().parents[1]
        for filename in ["tasks/tasks.py", "worker/build_job.py", "worker/run_worker.py", "lifecycle/client.py"]:
            tree = ast.parse((root / filename).read_text())
            imports = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
            imports += [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
            self.assertFalse(any(name and (name.startswith("docker") or "pool_manager" in name) for name in imports), filename)

    def test_missing_controller_returns_failure_without_fallback(self):
        with patch.object(tasks, "request", side_effect=ConnectionRefusedError), patch.object(tasks, "_dispatch_webhook") as callback:
            result = tasks.run_submission({"idempotency_key": "job"})
        self.assertIn("error", result)
        callback.assert_called_once()

    def test_callback_runs_after_controller_returns(self):
        events = []
        with patch.object(tasks, "request", side_effect=lambda *args: events.append("controller-finished") or {"exit_code": 0}), patch.object(tasks, "_dispatch_webhook", side_effect=lambda *args: events.append("callback")):
            result = tasks.run_submission({})
        self.assertEqual(events, ["controller-finished", "callback"])
        self.assertEqual(result["exit_code"], 0)

    def test_build_client_passes_no_caller_docker_options(self):
        with patch.object(client, "request", return_value={"success": True}) as call:
            client.build_image({"name": "safe", "dockerfile": "malicious", "dependencies": []})
        call.assert_called_once_with("build", "build", {"name": "safe"})


if __name__ == "__main__":
    unittest.main()
