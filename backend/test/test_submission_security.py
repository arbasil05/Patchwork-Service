"""Isolated admission tests. No live Redis, Docker or HTTP service."""
import asyncio
import hashlib
import unittest
from unittest.mock import Mock, MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from redis.exceptions import WatchError, ConnectionError
from config.settings import Settings, settings
from dependencies.deps import verify_client
from schema.ticketSchema import ExecuteRequest, SourceFile, ExecutionLimits
from services import submission_policy as policy
from services.submission_queue import enqueue_submission, SubmissionConflict
from services.request_limits import SubmissionBodyLimit
from routes import tickets
from tasks import tasks


def request(**changes):
    payload = dict(idempotency_key=str(uuid4()), image_tag="python:approved",
                   files=[{"filename": "test_main.py", "content": "assert True"}],
                   test_command="pytest")
    payload.update(changes)
    return ExecuteRequest.model_validate(payload)


class AuthenticationTests(unittest.TestCase):
    def test_real_secret_maps_to_stable_identity_and_rotation_preserves_owner(self):
        for key in ("a" * 40, "b" * 40):
            with patch.object(settings, "AUTH_MODE", "api_key"), patch.object(settings, "EXECUTION_API_KEY_HASHES", {"college": hashlib.sha256(key.encode()).hexdigest()}):
                self.assertEqual(verify_client(key), {"client_id": "college"})
                for bad in (None, "ptch_forged", "c" * 40):
                    with self.assertRaises(HTTPException) as caught:
                        verify_client(bad)
                    self.assertEqual(caught.exception.status_code, 401)

    def test_unconfigured_auth_fails_closed(self):
        with patch.object(settings, "AUTH_MODE", "api_key"), patch.object(settings, "EXECUTION_API_KEY_HASHES", {}):
            with self.assertRaises(HTTPException) as caught:
                verify_client("a" * 40)
            self.assertEqual(caught.exception.status_code, 503)

    def test_anonymous_requires_explicit_development_opt_in(self):
        with patch.object(settings, "AUTH_MODE", "none"):
            for environment, enabled in [("production", True), ("development", False)]:
                with patch.object(settings, "ENVIRONMENT", environment), patch.object(settings, "ALLOW_INSECURE_ANONYMOUS", enabled):
                    with self.assertRaises(HTTPException):
                        verify_client(None)
            with patch.object(settings, "ENVIRONMENT", "development"), patch.object(settings, "ALLOW_INSECURE_ANONYMOUS", True):
                self.assertEqual(verify_client(None)["client_id"], "anonymous")

    def test_invalid_or_duplicate_hash_configuration_rejected(self):
        for mapping in ({"a": "plaintext"}, {"a": "a" * 64, "b": "a" * 64}, {"bad/id": "a" * 64}):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None, EXECUTION_API_KEY_HASHES=mapping)


class RequestTests(unittest.TestCase):
    def test_paths_cannot_escape_or_alias(self):
        for path in ("../x", "/etc/passwd", "a/../b", "a//b", "./a", "a/", "C:/x", "a\\b", "a\x00b"):
            with self.subTest(path=path), self.assertRaises(ValidationError):
                SourceFile(filename=path, content="")
        self.assertEqual(SourceFile(filename="src/hello world.py", content="").filename, "src/hello world.py")

    def test_duplicate_and_parent_file_conflicts_rejected(self):
        for paths in (("a", "a"), ("a", "a/b"), ("a/b", "a")):
            with self.assertRaises(ValidationError):
                request(files=[{"filename": path, "content": ""} for path in paths])

    def test_dependency_install_base_ref_and_unknown_options_rejected(self):
        for change in ({"dependencies": ["evil"]}, {"base_ref": "other-job"}, {"privileged": True}):
            with self.assertRaises(ValidationError):
                request(**change)

    def test_resource_limits_are_positive_bounded_integers(self):
        for limits in ({"timeout_seconds": 0}, {"timeout_seconds": 121}, {"memory_mb": 513}, {"pids_limit": 257}, {"pids_limit": True}, {"memory_mb": "256"}):
            with self.assertRaises(ValidationError):
                ExecutionLimits(**limits)

    def test_byte_limits_and_file_count(self):
        with self.assertRaises(ValidationError):
            SourceFile(filename="a", content="é" * 600_000)
        with self.assertRaises(ValidationError):
            request(files=[{"filename": str(i), "content": "a" * 800_000} for i in range(3)])
        with self.assertRaises(ValidationError):
            request(files=[{"filename": str(i), "content": ""} for i in range(129)])
        with self.assertRaises(ValidationError):
            request(metadata={"x": "a" * 16_385})

    def test_active_pool_is_required_and_ambiguous_pools_rejected(self):
        pool = {"image_tag": "python:approved", "status": "active", "max_containers": 2}
        with patch.object(policy, "list_pool_defs", return_value=[pool]):
            self.assertEqual(policy.authorize_submission(request()), pool)
        for pools in ([], [pool, pool], [{**pool, "status": "suspended"}], [{**pool, "max_containers": 0}]):
            with patch.object(policy, "list_pool_defs", return_value=pools), self.assertRaises(ValueError):
                policy.authorize_submission(request())

    def test_policy_storage_failure_never_admits_submission(self):
        with patch.object(policy, "list_pool_defs", side_effect=ConnectionError), self.assertRaises(ConnectionError):
            policy.authorize_submission(request())

    def test_callback_requires_exact_configured_endpoint(self):
        with patch.object(settings, "EXECUTION_CALLBACK_URLS", ["https://college.example/results"]):
            policy.validate_callback("https://college.example/results")
            for url in ("http://127.0.0.1/", "https://college.example/other", "https://college.example/results?target=internal", "https://college.example/results#fragment", "https://user:pass@college.example/results"):
                with self.assertRaises(ValueError):
                    policy.validate_callback(url)

    def test_webhook_is_revalidated_and_redirects_disabled(self):
        with patch.object(settings, "EXECUTION_CALLBACK_URLS", []), patch.object(tasks.requests, "post") as post:
            tasks._dispatch_webhook("http://127.0.0.1/", "job", "completed", {})
            post.assert_not_called()
        with patch.object(settings, "EXECUTION_CALLBACK_URLS", ["https://college.example/results"]), patch.object(tasks.requests, "post") as post:
            tasks._dispatch_webhook("https://college.example/results", "job", "completed", {})
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            self.assertTrue(post.call_args.kwargs["stream"])


class AtomicEnqueueTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.pipe = self.connection.pipeline.return_value.__enter__.return_value
        self.pipe.get.return_value = None
        self.pipe.exists.return_value = False
        self.queue = Mock()
        self.req = request()

    def test_enqueue_and_owner_share_one_transaction(self):
        self.assertEqual(enqueue_submission(self.connection, self.queue, self.req, "college"), str(self.req.idempotency_key))
        self.pipe.multi.assert_called_once()
        self.pipe.execute.assert_called_once()
        self.assertIs(self.queue.enqueue_call.call_args.kwargs["pipeline"], self.pipe)
        self.assertEqual(self.pipe.set.call_count, 2)

    def test_repeated_identical_request_does_not_enqueue_twice(self):
        enqueue_submission(self.connection, self.queue, self.req, "college")
        fingerprint = self.pipe.set.call_args_list[1].args[1]
        self.pipe.get.side_effect = [b"college", fingerprint.encode()]
        enqueue_submission(self.connection, self.queue, self.req, "college")
        self.queue.enqueue_call.assert_called_once()

    def test_other_owner_changed_payload_and_partial_state_conflict(self):
        for values in ([b"other", b"hash"], [b"college", b"different"], [b"college", None], [None, b"hash"]):
            self.pipe.get.side_effect = values
            with self.assertRaises(SubmissionConflict):
                enqueue_submission(self.connection, self.queue, self.req, "college")
        self.queue.enqueue_call.assert_not_called()

    def test_orphan_rq_job_is_not_overwritten(self):
        self.pipe.exists.return_value = True
        with self.assertRaises(SubmissionConflict):
            enqueue_submission(self.connection, self.queue, self.req, "college")
        self.queue.enqueue_call.assert_not_called()

    def test_watch_conflict_retries(self):
        self.pipe.execute.side_effect = [WatchError(), None]
        enqueue_submission(self.connection, self.queue, self.req, "college")
        self.assertEqual(self.pipe.execute.call_count, 2)

    def test_enqueue_failure_does_not_commit_owner(self):
        self.queue.enqueue_call.side_effect = RuntimeError("failed before commit")
        with self.assertRaises(RuntimeError):
            enqueue_submission(self.connection, self.queue, self.req, "college")
        self.pipe.execute.assert_not_called()

    def test_route_denies_before_enqueue(self):
        with patch.object(tickets, "authorize_submission", side_effect=ValueError("unavailable")), patch.object(tickets, "enqueue_submission") as enqueue:
            with self.assertRaises(HTTPException) as caught:
                tickets.submit_ticket(self.req, {"client_id": "college"})
            self.assertEqual(caught.exception.status_code, 403)
            enqueue.assert_not_called()

    def test_status_does_not_fetch_another_clients_job(self):
        with patch.object(tickets.sync_redis_conn, "get", return_value=b"other"), patch.object(tickets.Job, "fetch") as fetch:
            with self.assertRaises(HTTPException) as caught:
                tickets.get_status("job", {"client_id": "college"})
            self.assertEqual(caught.exception.status_code, 404)
            fetch.assert_not_called()


class BodyLimitTests(unittest.TestCase):
    def test_chunked_oversized_body_rejected_before_application(self):
        called, sent = [], []
        messages = iter([{"type": "http.request", "body": b"123", "more_body": True},
                         {"type": "http.request", "body": b"456", "more_body": False}])
        async def receive():
            return next(messages)
        async def send(message):
            sent.append(message)
        async def app(*args):
            called.append(True)
        asyncio.run(SubmissionBodyLimit(app, limit=5)({"type": "http", "path": "/v1/execute"}, receive, send))
        self.assertEqual(called, [])
        self.assertEqual(sent[0]["status"], 413)


if __name__ == "__main__":
    unittest.main()
