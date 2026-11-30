"""Execution lifecycle with real disposable SQLite, mocked Docker/processes."""
import io
import tarfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import docker

import test_lifecycle_ledger as ledger_fixture
from lifecycle.controller import Controller, LEDGER, RESERVATION, MANAGED
from lifecycle.execution import read_regular_file, stage_archive, collect_report, upload_workspace
from lifecycle.ledger import LedgerError
from schema.ticketSchema import ExecuteRequest


class ControllerTests(unittest.TestCase):
    fresh = ledger_fixture.LedgerTests.fresh
    claim = ledger_fixture.LedgerTests.claim

    def setUp(self):
        ledger_fixture.LedgerTests.setUp(self)
        self.docker = Mock()
        self.docker.info.return_value = {"ID": "test-daemon"}
        self.controller = Controller(self.db, self.docker)
        self.controller.ready = True

    def allocated(self, busy=True):
        token = self.fresh()
        if busy:
            self.claim()
        container = Mock(id="immutable-id-1", labels={LEDGER: self.db.identity, RESERVATION: token})
        return token, container

    def test_verified_removal_releases_capacity(self):
        token, container = self.allocated()
        self.docker.containers.get.side_effect = [container, docker.errors.NotFound("gone")]
        self.assertTrue(self.controller.destroy(token))
        container.remove.assert_called_once_with(force=True, v=True)
        self.assertEqual(self.db.records()[0]["state"], "destroyed")

    def test_delete_return_without_absence_does_not_release_capacity(self):
        token, container = self.allocated()
        self.docker.containers.get.return_value = container
        self.assertFalse(self.controller.destroy(token))
        self.assertEqual(self.db.records()[0]["state"], "quarantined")
        with self.assertRaises(LedgerError):
            self.db.reserve("image:tag", 1, "replacement")

    def test_docker_error_keeps_container_quarantined(self):
        token, container = self.allocated()
        self.docker.containers.get.side_effect = docker.errors.APIError("unavailable")
        self.assertFalse(self.controller.destroy(token))
        self.assertEqual(self.db.records()[0]["state"], "quarantined")

    def test_daemon_switch_does_not_verify_against_wrong_store(self):
        token, container = self.allocated()
        self.db.bind_daemon("original")
        self.assertFalse(self.controller.destroy(token))
        self.docker.containers.get.assert_not_called()

    def test_uncertain_create_absence_never_releases_reservation(self):
        token = self.db.reserve("image:tag", 1, "uncertain")
        self.docker.containers.get.side_effect = docker.errors.NotFound("not visible yet")
        self.assertFalse(self.controller.destroy(token))
        self.assertEqual(self.db.records()[0]["state"], "quarantined")

    def test_recovery_destroys_previous_idle_instead_of_adopting(self):
        token, container = self.allocated(busy=False)
        self.docker.containers.list.return_value = [container]
        self.docker.containers.get.side_effect = [container, docker.errors.NotFound("gone")]
        self.controller.recover()
        self.assertTrue(self.controller.ready)
        self.assertEqual(self.db.records()[0]["state"], "destroyed")

    def test_unknown_existing_container_blocks_startup(self):
        self.docker.containers.list.return_value = [Mock(labels={})]
        with self.assertRaises(LedgerError):
            self.controller.recover()
        self.assertFalse(self.controller.ready)

    def test_redis_failure_does_not_skip_quarantine_teardown(self):
        token, container = self.allocated()
        self.db.quarantine(token, "retry")
        self.docker.containers.get.side_effect = [container, docker.errors.NotFound("gone")]
        with patch("lifecycle.controller.list_pool_defs", side_effect=RuntimeError("Redis lost")), self.assertRaises(RuntimeError):
            self.controller.maintain()
        self.assertEqual(self.db.records()[0]["state"], "destroyed")

    def test_process_setup_failure_still_destroys_consumed_container(self):
        token, container = self.allocated(busy=False)
        self.docker.containers.get.side_effect = [container, docker.errors.NotFound("gone")]
        req = ExecuteRequest(idempotency_key=uuid4(), image_tag="image:tag", files=[{"filename": "main.py", "content": ""}], test_command="python main.py")
        with patch("lifecycle.controller.authorize_submission", return_value={}), patch("lifecycle.controller.multiprocessing.get_context", side_effect=RuntimeError):
            result = self.controller.execute(req.model_dump(mode="json"))
        self.assertTrue(result["cleanup_verified"])
        row = self.db.records()[0]
        self.assertEqual((row["state"], row["consumed"]), ("destroyed", 1))

    def test_provision_security_profile_and_immutable_image(self):
        image = Mock(id="sha256:trusted", labels={"io.patchwork.runtime": "python"}, attrs={"Config": {}})
        self.docker.images.get.return_value = image
        container = Mock(id="new-id", status="running")
        self.docker.containers.create.return_value = container
        token = self.controller.provision({"image_tag": "image:tag", "max_containers": 2})
        kwargs = self.docker.containers.create.call_args.kwargs
        self.assertEqual(self.docker.containers.create.call_args.args, ("sha256:trusted",))
        self.assertTrue(kwargs["read_only"])
        self.assertEqual(kwargs["network_mode"], "none")
        self.assertEqual(kwargs["cap_drop"], ["ALL"])
        self.assertEqual(kwargs["security_opt"], ["no-new-privileges:true"])
        self.assertEqual(kwargs["labels"][RESERVATION], token)
        self.assertEqual(self.db.records()[0]["state"], "idle")

    def execution_fixture(self):
        token, container = self.allocated(busy=False)
        container.attrs = {"HostConfig": {"Memory": 256 * 1024 * 1024, "MemorySwap": 256 * 1024 * 1024,
                                           "PidsLimit": 256, "NanoCpus": 1_000_000_000}}
        self.docker.containers.get.side_effect = [container, container, docker.errors.NotFound("gone")]
        context, receiver, sender = Mock(), Mock(), Mock()
        context.Pipe.return_value = (receiver, sender)
        context.Process.return_value.pid = 123
        req = ExecuteRequest(idempotency_key=uuid4(), image_tag="image:tag", files=[{"filename": "main.py", "content": ""}], test_command="python main.py")
        return token, context, receiver, req

    def test_result_returns_only_after_verified_destruction(self):
        token, context, receiver, req = self.execution_fixture()
        receiver.poll.return_value = True
        receiver.recv.side_effect = [{"event": "started"}, {"event": "collecting"},
                                     {"event": "result", "result": {"stdout": "ok", "stderr": "", "exit_code": 0}}]
        def start():
            row = self.db.records()[0]
            self.assertEqual((row["state"], row["consumed"]), ("busy", 1))
        context.Process.return_value.start.side_effect = start
        with patch("lifecycle.controller.authorize_submission", return_value={}), patch("lifecycle.controller.multiprocessing.get_context", return_value=context):
            result = self.controller.execute(req.model_dump(mode="json"))
        self.assertEqual(result["stdout"], "ok")
        self.assertTrue(result["cleanup_verified"])
        self.assertEqual(self.db.records()[0]["state"], "destroyed")

    def test_watchdog_kills_helper_and_destroys_container(self):
        token, context, receiver, req = self.execution_fixture()
        with patch("lifecycle.controller.authorize_submission", return_value={}), patch("lifecycle.controller.multiprocessing.get_context", return_value=context), patch("lifecycle.controller.time.monotonic", side_effect=[0, 0, 16, 20]):
            result = self.controller.execute(req.model_dump(mode="json"))
        self.assertTrue(result["timed_out"])
        self.assertTrue(result["cleanup_verified"])
        context.Process.return_value.kill.assert_called_once()

    def test_unverified_limits_prevent_helper_start(self):
        token, context, receiver, req = self.execution_fixture()
        # Alter effective daemon configuration, simulating ignored updates.
        container = Mock(labels={LEDGER: self.db.identity, RESERVATION: token}, attrs={"HostConfig": {}})
        self.docker.containers.get.side_effect = [container, container, docker.errors.NotFound("gone")]
        with patch("lifecycle.controller.authorize_submission", return_value={}), patch("lifecycle.controller.multiprocessing.get_context", return_value=context):
            result = self.controller.execute(req.model_dump(mode="json"))
        context.Process.assert_not_called()
        self.assertIn("error", result)
        self.assertTrue(result["cleanup_verified"])


class ArtifactTests(unittest.TestCase):
    def archive(self, name="test-report.json", kind=tarfile.REGTYPE, content=b"{}"):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            member = tarfile.TarInfo(name)
            member.type, member.size = kind, len(content) if kind == tarfile.REGTYPE else 0
            archive.addfile(member, io.BytesIO(content) if member.size else None)
        return stream.getvalue()

    def test_regular_report_is_read_without_host_extraction(self):
        container = Mock()
        container.get_archive.return_value = ([self.archive()], {"size": 2})
        self.assertEqual(read_regular_file(container, "/workspace/test-report.json", 100), b"{}")

    def test_links_special_files_and_wrong_paths_rejected(self):
        for kind, name in [(tarfile.SYMTYPE, "test-report.json"), (tarfile.FIFOTYPE, "test-report.json"), (tarfile.REGTYPE, "../../escape")]:
            container = Mock()
            container.get_archive.return_value = ([self.archive(name, kind)], {"size": 2})
            with self.assertRaises(ValueError):
                read_regular_file(container, "/workspace/test-report.json", 100)

    def test_node_dependencies_are_linked_from_immutable_image(self):
        req = ExecuteRequest(idempotency_key=uuid4(), image_tag="image", files=[{"filename": "src/a.js", "content": "hello"}], test_command="npm test")
        data = stage_archive(req, b'{"scripts":{"test":"jest"}}')
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            self.assertEqual(archive.getmember("src/a.js").uid, 1000)
            self.assertEqual(archive.getmember("node_modules").linkname, "/opt/patchwork/node/node_modules")

    def test_tmpfs_report_uses_bounded_exec_and_rejects_links(self):
        client = Mock()
        client.api.exec_create.return_value = {"Id": "collector"}
        client.api.exec_inspect.return_value = {"Running": False, "ExitCode": 0}
        client.api.exec_start.return_value = [(self.archive(), None)]
        self.assertEqual(collect_report(client, "container"), b"{}")
        client.api.exec_start.return_value = [(self.archive(kind=tarfile.SYMTYPE), None)]
        with self.assertRaises(ValueError):
            collect_report(client, "container")
        client.api.exec_start.return_value = [(b"x" * (1024 * 1024 + 65_537), None)]
        with self.assertRaises(ValueError):
            collect_report(client, "container")

    def test_read_only_workspace_staging_checks_tar_exit(self):
        client = Mock()
        client.api.exec_create.return_value = {"Id": "stager"}
        attached = client.api.exec_start.return_value
        attached._sock.recv.return_value = b""
        client.api.exec_inspect.return_value = {"Running": False, "ExitCode": 2}
        with self.assertRaises(RuntimeError):
            upload_workspace(client, "container", b"archive")
        attached.close.assert_called_once()
        client.api.exec_create.assert_called_once()
        self.assertEqual(client.api.exec_create.call_args.kwargs["user"], "1000:1000")


if __name__ == "__main__":
    unittest.main()
