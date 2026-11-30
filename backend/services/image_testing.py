"""Authoritative testing defaults for custom images (no Docker or storage I/O)."""
import re

RUNTIME_LABEL = "io.patchwork.runtime"
REPORT_PATH = "/workspace/test-report.json"


def normalize_package_name(runtime: str, name: str) -> str:
    if runtime == "python":
        return re.sub(r"[-_.]+", "-", name).lower()
    return name.lower()


def get_testing_config(image_def: dict) -> dict:
    """Describe the next build, never infer what an existing image contains."""
    runtime = image_def.get("runtime")
    names = {
        normalize_package_name(runtime, dep["name"])
        for dep in image_def.get("dependencies", [])
    }
    if runtime == "python":
        dependencies = [
            {"name": "pytest", "version": "8.4.1"},
            {"name": "pytest-json-report", "version": "1.5.0"},
        ]
        if "django" in names:
            dependencies.append({"name": "pytest-django", "version": "4.11.1"})
        framework = "pytest"
        command = f"pytest --json-report --json-report-file={REPORT_PATH}"
        report_format = "pytest-json"
    elif runtime == "node":
        dependencies = [{"name": "jest", "version": "29.7.0"}]
        if "express" in names:
            dependencies.append({"name": "supertest", "version": "6.3.4"})
        framework = "jest"
        command = f"npm test -- --json --outputFile={REPORT_PATH}"
        report_format = "jest-json"
    else:
        raise ValueError(f"Unknown runtime: {runtime}")
    return {
        "enabled": True,
        "framework": framework,
        "dependencies": dependencies,
        "default_test_command": command,
        "report_format": report_format,
        "report_path": REPORT_PATH,
    }


def is_builtin_dependency(image_def: dict, name: str) -> bool:
    runtime = image_def["runtime"]
    normalized = normalize_package_name(runtime, name)
    return any(
        normalize_package_name(runtime, dep["name"]) == normalized
        for dep in get_testing_config(image_def)["dependencies"]
    )


def get_application_dependencies(image_def: dict) -> list[dict]:
    """Keep user dependencies separate; built-in pins take precedence over old copies.

    Do not mutate persisted declarations. Sort canonical names so reordering the
    admin dependency list cannot change generated files or image hashes.
    """
    runtime = image_def["runtime"]
    builtins = {
        normalize_package_name(runtime, dep["name"])
        for dep in get_testing_config(image_def)["dependencies"]
    }
    dependencies = {}
    for dep in image_def.get("dependencies", []):
        name, version = dep.get("name"), dep.get("version")
        if not name or not version:
            continue
        canonical = normalize_package_name(runtime, name)
        if canonical in builtins:
            continue
        if canonical in dependencies and dependencies[canonical]["version"] != version:
            raise ValueError(f"Conflicting versions for dependency '{name}'")
        dependencies[canonical] = {"name": canonical, "version": version}
    return [dependencies[name] for name in sorted(dependencies)]
