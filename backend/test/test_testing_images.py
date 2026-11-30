"""Isolated tests: no live Redis/Docker/API, no tracked definition writes.

Run from backend: python -B -m unittest discover -s test -p test_testing_images.py -v
Do not discover the older manual scripts alongside this suite.
"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import docker
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services import image_build
from services.image_testing import get_testing_config, RUNTIME_LABEL
from storage import image_defs
from schema.imageSchema import ImageDefOut
from worker import build_job

# The legacy pool module constructs a Docker client at import. Never contact a
# real daemon, even during test collection. Redis constructors do not connect.
with patch("docker.from_env", return_value=Mock()):
    from tasks.pool import pool_manager
from routes import admin_images
from dependencies.auth import get_current_admin


def definition(runtime="python", dependencies=None):
    return {"name": "mango", "runtime": runtime, "dependencies": dependencies or []}


def dep(name, version="1.0.0"):
    return {"name": name, "version": version}


class GenerationTests(unittest.TestCase):
    def test_generic_python_is_testing_ready_without_django(self):
        context = image_build.generate_build_context(definition())
        requirements = context["dependency_file_content"].splitlines()
        self.assertEqual(requirements, ["pytest==8.4.1", "pytest-json-report==1.5.0"])
        self.assertEqual(context["testing"]["default_test_command"],
                         "pytest --json-report --json-report-file=/workspace/test-report.json")
        self.assertEqual(context["testing"]["report_format"], "pytest-json")
        self.assertIn("COPY pytest.ini /opt/patchwork/pytest.ini", context["dockerfile"])
        self.assertIn('ENV PYTEST_ADDOPTS="-c /opt/patchwork/pytest.ini --rootdir=/workspace"', context["dockerfile"])
        self.assertIn("testpaths = /workspace", context["extra_files"]["pytest.ini"])
        self.assertIn("pythonpath = /workspace", context["extra_files"]["pytest.ini"])
        self.assertEqual(json.loads(context["extra_files"]["testing.json"]), context["testing"])

    def test_django_plugin_is_conditional_and_python_duplicates_are_normalized(self):
        original = definition(dependencies=[dep("Django", "5.2.6"), dep("pytest_json_report", "0.1"), dep("PyTest", "7.0"), dep("requests", "2.34.2")])
        unchanged = copy.deepcopy(original)
        context = image_build.generate_build_context(original)
        lines = context["dependency_file_content"].splitlines()
        self.assertEqual(len(lines), 5)
        for line in ("django==5.2.6", "pytest==8.4.1", "pytest-json-report==1.5.0", "pytest-django==4.11.1", "requests==2.34.2"):
            self.assertIn(line, lines)
        self.assertEqual(original, unchanged)

    def test_generic_node_script_and_pinned_dev_dependencies(self):
        context = image_build.generate_build_context(definition("node", [dep("lodash", "4.17.21")]))
        package = json.loads(context["dependency_file_content"])
        self.assertEqual(package["dependencies"], {"lodash": "4.17.21"})
        self.assertEqual(package["devDependencies"], {"jest": "29.7.0"})
        self.assertEqual(package["name"], "mango")
        self.assertEqual(package["version"], "1.0.0")
        self.assertEqual(package["scripts"]["test"], "jest --runInBand --config=/opt/patchwork/jest.config.cjs")
        self.assertEqual(context["testing"]["default_test_command"], "npm test -- --json --outputFile=/workspace/test-report.json")
        self.assertIn("npm install --include=dev --omit=optional", context["dockerfile"])
        self.assertIn("ENV NODE_ENV=development", context["dockerfile"])
        self.assertNotIn("npm ci", context["dockerfile"])
        self.assertIn("rootDir: '/workspace'", context["extra_files"]["jest.config.cjs"])
        self.assertIn("COPY jest.config.cjs /opt/patchwork/jest.config.cjs", context["dockerfile"])

    def test_express_support_moves_duplicate_testing_copies_to_dev_dependencies(self):
        original = definition("node", [dep("express", "5.1.0"), dep("jest", "28.0.0"), dep("supertest", "7.0.0"), dep("dotenv", "17.2.1")])
        unchanged = copy.deepcopy(original)
        package = json.loads(image_build.generate_build_context(original)["dependency_file_content"])
        self.assertEqual(package["dependencies"], {"dotenv": "17.2.1", "express": "5.1.0"})
        self.assertEqual(package["devDependencies"], {"jest": "29.7.0", "supertest": "6.3.4"})
        self.assertFalse(package["dependencies"].keys() & package["devDependencies"].keys())
        self.assertEqual(original, unchanged)

    def test_manually_selected_optional_test_tool_is_preserved_without_framework(self):
        package = json.loads(image_build.generate_build_context(definition("node", [dep("supertest", "6.3.4")]))["dependency_file_content"])
        self.assertEqual(package["dependencies"], {"supertest": "6.3.4"})
        self.assertEqual(package["devDependencies"], {"jest": "29.7.0"})

    def test_generated_images_keep_bases_users_and_runtime_labels(self):
        for runtime, base in [("python", "python:3.12.11-slim-bookworm"), ("node", "node:22-bookworm-slim")]:
            with self.subTest(runtime=runtime):
                context = image_build.generate_build_context(definition(runtime))
                self.assertIn(f"FROM {base}", context["dockerfile"])
                self.assertIn("USER runner", context["dockerfile"])
                self.assertIn(f'LABEL {RUNTIME_LABEL}="{runtime}"', context["dockerfile"])
                self.assertNotIn("COPY testing.json /workspace", context["dockerfile"])

    def test_hash_is_deterministic_and_ignores_dependency_order_and_job_state(self):
        original = definition("node", [dep("express", "5.1.0"), dep("dotenv", "17.2.1")])
        reordered = {**original, "dependencies": list(reversed(original["dependencies"])), "status": "building", "updated_at": "later", "image_tag": "old", "build_log": "log"}
        self.assertEqual(image_build.compute_image_content_hash(original), image_build.compute_image_content_hash(reordered))
        self.assertEqual(image_build.generate_build_context(original), image_build.generate_build_context(reordered))

    def test_hash_covers_templates_dependencies_configs_and_default_command(self):
        original = definition()
        baseline = image_build.compute_image_content_hash(original)
        context = image_build.generate_build_context(original)
        for field in ("dockerfile", "dependency_file_content"):
            with self.subTest(field=field):
                changed = copy.deepcopy(context)
                changed[field] += "\n# changed\n"
                self.assertNotEqual(baseline, image_build.compute_image_content_hash(original, changed))
        for filename in context["extra_files"]:
            changed = copy.deepcopy(context)
            changed["extra_files"][filename] += "\n"
            self.assertNotEqual(baseline, image_build.compute_image_content_hash(original, changed))
        with patch.object(image_build, "PYTHON_BASELINE_DOCKERFILE", image_build.PYTHON_BASELINE_DOCKERFILE.replace("3.12.11", "3.12.12")):
            self.assertNotEqual(baseline, image_build.compute_image_content_hash(original))
        for field, value in [("default_test_command", "pytest -q"), ("dependencies", [dep("pytest", "8.4.2"), dep("pytest-json-report", "1.5.0")])]:
            changed_testing = {**get_testing_config(original), field: value}
            with patch.object(image_build, "get_testing_config", return_value=changed_testing):
                self.assertNotEqual(baseline, image_build.compute_image_content_hash(original))
        self.assertNotEqual(baseline, image_build.compute_image_content_hash(definition(dependencies=[dep("requests", "2.34.2")])))

    def test_build_uses_preview_bytes_once_and_cleans_up_for_both_runtimes(self):
        for runtime in ("python", "node"):
            with self.subTest(runtime=runtime):
                image_def = definition(runtime)
                preview = image_build.generate_build_context(image_def)
                expected_hash = image_build.compute_image_content_hash(image_def)
                client = Mock()
                client.images.get.side_effect = docker.errors.ImageNotFound("not built")
                paths = []

                def inspect_build(**kwargs):
                    directory = Path(kwargs["path"])
                    paths.append(directory)
                    expected = {"Dockerfile": preview["dockerfile"], preview["dependency_file_name"]: preview["dependency_file_content"], **preview["extra_files"]}
                    actual = {path.name: path.read_bytes().decode("utf-8") for path in directory.iterdir()}
                    self.assertEqual(actual, expected)
                    self.assertEqual(kwargs["tag"], f"patchwork/mango:{expected_hash}")
                    return Mock(), iter([{"stream": "built\n"}])

                client.images.build.side_effect = inspect_build
                with patch.object(image_build.docker, "from_env", return_value=client), patch.object(image_build, "generate_build_context", wraps=image_build.generate_build_context) as generate:
                    result = image_build.build_image(image_def)
                    generate.assert_called_once_with(image_def)
                self.assertTrue(result["success"])
                self.assertEqual(result["testing"], preview["testing"])
                self.assertEqual(result["log"], "built\n")
                self.assertFalse(paths[0].exists())

    def test_failed_build_cleans_context_and_returns_error_log(self):
        client = Mock()
        client.images.get.side_effect = docker.errors.ImageNotFound("missing")
        paths = []

        def fail(**kwargs):
            paths.append(Path(kwargs["path"]))
            raise docker.errors.BuildError("bad build", [{"error": "test failure"}])

        client.images.build.side_effect = fail
        with patch.object(image_build.docker, "from_env", return_value=client):
            result = image_build.build_image(definition())
        self.assertFalse(result["success"])
        self.assertIsNone(result["testing"])
        self.assertIn("test failure", result["log"])
        self.assertFalse(paths[0].exists())

    def test_cached_build_still_returns_testing_snapshot(self):
        client = Mock()
        with patch.object(image_build.docker, "from_env", return_value=client):
            result = image_build.build_image(definition())
        self.assertTrue(result["success"])
        self.assertEqual(result["testing"], get_testing_config(definition()))
        client.images.build.assert_not_called()


class DefinitionAndApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="patchwork_testing_test_")
        self.addCleanup(self.directory.cleanup)
        self.storage = patch.object(image_defs, "STORAGE_DIR", self.directory.name)
        self.storage.start()
        self.addCleanup(self.storage.stop)
        app = FastAPI()
        app.include_router(admin_images.router, prefix="/api")
        app.dependency_overrides[get_current_admin] = lambda: "isolated-test-admin"
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.queue = patch.object(admin_images, "image_builds_queue", Mock())
        self.mock_queue = self.queue.start()
        self.addCleanup(self.queue.stop)

    def create(self, runtime="python"):
        response = self.client.post("/api/admin/images", json={"name": "mango", "runtime": runtime})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_create_list_detail_expose_testing_and_no_false_build_claim(self):
        created = self.create()
        self.assertEqual(created["testing"]["framework"], "pytest")
        self.assertTrue(created["testing"]["enabled"])
        self.assertIsNone(created["built_testing"])
        self.assertEqual(created["dependencies"], [])
        self.assertEqual(self.client.get("/api/admin/images/mango").json(), created)
        self.assertEqual(self.client.get("/api/admin/images").json(), [created])
        stored = json.loads((Path(self.directory.name) / "mango.json").read_text())
        self.assertEqual(stored["testing"], created["testing"])

    def test_legacy_load_is_read_only_and_preserves_existing_image_status_and_tag(self):
        legacy = {**definition("node", [dep("express", "5.1.0")]), "image_tag": "patchwork/mango:legacy", "status": "success", "created_at": "before", "updated_at": "before"}
        path = Path(self.directory.name) / "mango.json"
        original = json.dumps(legacy).encode()
        path.write_bytes(original)
        loaded = self.client.get("/api/admin/images/mango").json()
        self.assertEqual(loaded["image_tag"], legacy["image_tag"])
        self.assertEqual(loaded["status"], "success")
        self.assertEqual(loaded["testing"]["framework"], "jest")
        self.assertIsNone(loaded["built_testing"])
        self.assertEqual(path.read_bytes(), original)
        # The output schema can still parse old callers' raw definitions too.
        self.assertIsNone(ImageDefOut.model_validate(legacy).testing)

    def test_application_dependency_workflow_updates_conditional_testing_and_preview(self):
        self.create("node")
        lookup = {"exists": True, "name": "express", "latest_version": "5.1.0", "versions": ["5.1.0"]}
        with patch.object(admin_images, "search_npm_package", return_value=lookup):
            added = self.client.post("/api/admin/images/mango/dependencies", json=dep("express", "5.1.0"))
        self.assertEqual(added.status_code, 200, added.text)
        self.assertIn(dep("supertest", "6.3.4"), added.json()["testing"]["dependencies"])
        preview = self.client.get("/api/admin/images/mango/preview-build")
        self.assertEqual(preview.json(), image_build.generate_build_context(image_defs.get_image_def("mango")))
        self.assertEqual(json.loads(preview.json()["dependency_file_content"])["dependencies"], {"express": "5.1.0"})
        removed = self.client.delete("/api/admin/images/mango/dependencies/express")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json()["dependencies"], [])
        self.assertEqual(removed.json()["testing"]["dependencies"], [dep("jest", "29.7.0")])

    def test_django_dependency_add_and_remove_toggle_integration(self):
        self.create()
        lookup = {"exists": True, "name": "Django", "latest_version": "5.2.6", "versions": ["5.2.6"]}
        with patch.object(admin_images, "search_pypi_package", return_value=lookup):
            added = self.client.post("/api/admin/images/mango/dependencies", json=dep("Django", "5.2.6"))
        self.assertEqual(added.status_code, 200)
        self.assertIn(dep("pytest-django", "4.11.1"), added.json()["testing"]["dependencies"])
        removed = self.client.delete("/api/admin/images/mango/dependencies/Django")
        self.assertEqual(removed.status_code, 200)
        self.assertNotIn(dep("pytest-django", "4.11.1"), removed.json()["testing"]["dependencies"])

    def test_mandatory_dependency_api_protection(self):
        self.create()
        for package in ("pytest", "PyTest", "pytest_json_report"):
            with self.subTest(package=package), patch.object(admin_images, "search_pypi_package") as registry:
                self.assertEqual(self.client.post("/api/admin/images/mango/dependencies", json=dep(package)).status_code, 409)
                self.assertEqual(self.client.delete(f"/api/admin/images/mango/dependencies/{package}").status_code, 409)
                registry.assert_not_called()
        self.assertEqual(image_defs.get_image_def("mango")["dependencies"], [])

    def test_build_remains_async_and_uses_existing_queue_options(self):
        self.create()
        queued = self.client.post("/api/admin/images/mango/build")
        self.assertEqual(queued.status_code, 200)
        self.assertEqual(queued.json()["status"], "queued")
        self.mock_queue.enqueue.assert_called_once_with(build_job.run_image_build, "mango", job_timeout=1200, result_ttl=86400, failure_ttl=86400)
        self.assertEqual(self.client.post("/api/admin/images/mango/build").status_code, 409)

    def test_successful_worker_stores_exact_build_snapshot(self):
        self.create()
        actual_testing = get_testing_config(definition())

        def build_then_edit(image_def):
            # A dependency edit while a build runs must not falsify its snapshot.
            image_defs.update_image_def("mango", {"dependencies": [dep("Django", "5.2.6")]})
            return {"success": True, "image_tag": "patchwork/mango:new", "log": "built", "testing": actual_testing}

        with patch.object(build_job, "build_image", side_effect=build_then_edit):
            build_job.run_image_build("mango")
        result = self.client.get("/api/admin/images/mango").json()
        self.assertEqual(result["built_testing"], actual_testing)
        self.assertNotEqual(result["testing"], result["built_testing"])
        self.assertEqual(result["status"], "success")

    def test_failed_worker_keeps_prior_testing_snapshot_and_tag(self):
        self.create()
        previous = get_testing_config(definition())
        image_defs.update_image_def("mango", {"status": "success", "image_tag": "patchwork/mango:previous", "built_testing": previous})
        with patch.object(build_job, "build_image", return_value={"success": False, "log": "failure"}):
            build_job.run_image_build("mango")
        result = image_defs.get_image_def("mango")
        self.assertEqual(result["built_testing"], previous)
        self.assertEqual(result["image_tag"], "patchwork/mango:previous")
        self.assertEqual(result["status"], "failed")


class PoolCompatibilityTests(unittest.TestCase):
    def test_labels_override_arbitrary_or_misleading_names(self):
        for runtime, tag in [("node", "patchwork/mango:abc"), ("python", "patchwork/node-tools:abc")]:
            with self.subTest(runtime=runtime), patch.object(pool_manager, "list_image_defs") as definitions:
                self.assertEqual(pool_manager.resolve_image_runtime(tag, Mock(labels={RUNTIME_LABEL: runtime})), runtime)
                definitions.assert_not_called()

    def test_legacy_definition_and_exact_static_repository_fallbacks(self):
        with patch.object(pool_manager, "list_image_defs", return_value=[{**definition("node"), "image_tag": "patchwork/mango:old"}]):
            for tag, runtime in [("patchwork/mango:old", "node"), ("patchwork-django:latest", "python"), ("patchwork-express:v1", "node")]:
                with self.subTest(tag=tag):
                    self.assertEqual(pool_manager.resolve_image_runtime(tag, Mock(labels={})), runtime)
            for tag in ("unrelated-node:latest", "other/patchwork-django:latest"):
                with self.assertRaises(ValueError):
                    pool_manager.resolve_image_runtime(tag, Mock(labels={}))

    def test_provisioning_retains_isolation_and_node_modules_visibility(self):
        for runtime in ("python", "node"):
            client = Mock()
            client.images.get.return_value.labels = {RUNTIME_LABEL: runtime}
            redis = Mock()
            with self.subTest(runtime=runtime), patch.object(pool_manager, "docker_client", client), patch.object(pool_manager, "redis_client", redis):
                name = pool_manager.provision_new_container("patchwork/mango:abc")
                options = client.containers.run.call_args.kwargs
                self.assertTrue(options["network_disabled"])
                self.assertEqual(options["mem_limit"], "256m")
                self.assertEqual(options["pids_limit"], 256)
                self.assertTrue(options["remove"])
                self.assertEqual(options["read_only"], runtime == "python")
                self.assertEqual("/workspace" in options["tmpfs"], runtime == "python")
                self.assertNotIn("/opt/patchwork", options["tmpfs"])
                if runtime == "python":
                    self.assertIn("size=64m,uid=1000,gid=1000", options["tmpfs"]["/workspace"])
                redis.sadd.assert_called_once_with("pool:patchwork/mango:abc:idle", name)

    def test_unknown_runtime_fails_before_container_creation(self):
        client = Mock()
        client.images.get.return_value.labels = {}
        with patch.object(pool_manager, "docker_client", client), patch.object(pool_manager, "list_image_defs", return_value=[]):
            with self.assertRaisesRegex(ValueError, "no runtime metadata"):
                pool_manager.provision_new_container("custom-node-name:tag")
        client.containers.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
