import json
import re
import os
import shutil
import tempfile
import docker
import hashlib
from services.image_testing import get_testing_config, get_application_dependencies

PYTHON_BASELINE_DOCKERFILE = """\
FROM python:3.12.11-slim-bookworm

LABEL io.patchwork.runtime="python"

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN useradd --create-home --shell /bin/bash runner

RUN apt-get update && \\
    apt-get install -y --no-install-recommends bash git && \\
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY pytest.ini /opt/patchwork/pytest.ini
COPY testing.json /opt/patchwork/testing.json
ENV PYTEST_ADDOPTS="-c /opt/patchwork/pytest.ini --rootdir=/workspace"

WORKDIR /workspace

USER runner

CMD ["tail", "-f", "/dev/null"]
"""

# Note: The baseline provided in the spec used `npm ci`.
# Since generating a fully accurate package-lock.json server-side without a real 
# node resolution environment is impractical, we have explicitly changed `npm ci` 
# to `npm install` in this Dockerfile template. This allows npm to resolve the tree 
# dynamically during the image build step based on the provided package.json.
NODE_BASELINE_DOCKERFILE = """\
FROM node:22-bookworm-slim

LABEL io.patchwork.runtime="node"
LABEL io.patchwork.workspace-layout="2"

ENV NODE_ENV=development
ENV NPM_CONFIG_UPDATE_NOTIFIER=false

RUN useradd --create-home --shell /bin/bash runner

WORKDIR /opt/patchwork/node

COPY package.json ./

RUN npm install --include=dev --omit=optional && \\
    npm cache clean --force

COPY jest.config.cjs /opt/patchwork/jest.config.cjs
COPY testing.json /opt/patchwork/testing.json

WORKDIR /workspace

USER runner

CMD ["tail", "-f", "/dev/null"]
"""

def generate_requirements_txt(dependencies: list[dict]) -> str:
    """Produces requirements.txt content pinning each dependency exactly."""
    lines = []
    for dep in dependencies:
        name = dep.get("name")
        version = dep.get("version")
        if name and version:
            lines.append(f"{name}=={version}")
    
    if not lines:
        return "# No dependencies specified\n"
        
    return "\n".join(lines) + "\n"

def generate_package_json(dependencies: list[dict], image_name: str,
                          testing_dependencies: list[dict] | None = None) -> str:
    """Produces a minimal valid package.json string."""
    sanitized_name = re.sub(r'[^a-z0-9-]', '', image_name.lower()) or "patchwork-node-env"
    
    deps_dict = {}
    for dep in dependencies:
        name = dep.get("name")
        version = dep.get("version")
        if name and version:
            deps_dict[name] = version
            
    package_json = {
        "name": sanitized_name,
        "version": "1.0.0",
        "description": f"Auto-generated environment for {image_name}",
        "dependencies": deps_dict,
        "devDependencies": {dep["name"]: dep["version"] for dep in (testing_dependencies or [])},
        "scripts": {"test": "jest --runInBand --config=/opt/patchwork/jest.config.cjs"},
    }
    
    return json.dumps(package_json, indent=2)

def get_baseline_dockerfile(runtime: str) -> str:
    """Returns the matching baseline template based on runtime."""
    if runtime == "python":
        return PYTHON_BASELINE_DOCKERFILE
    elif runtime == "node":
        return NODE_BASELINE_DOCKERFILE
    else:
        raise ValueError(f"Unknown runtime: {runtime}")

def generate_build_context(image_def: dict) -> dict:
    """
    Given an image definition, returns the full set of files and templates 
    needed to build the Docker image. This is pure string generation.
    """
    runtime = image_def.get("runtime")
    name = image_def.get("name", "unknown")
    testing = get_testing_config(image_def)
    dependencies = get_application_dependencies(image_def)
    extra_files = {"testing.json": json.dumps(testing, indent=2, sort_keys=True) + "\n"}
    
    dockerfile_content = get_baseline_dockerfile(runtime)
    
    if runtime == "python":
        dep_file_name = "requirements.txt"
        combined = sorted(dependencies + testing["dependencies"], key=lambda dep: dep["name"])
        dep_file_content = generate_requirements_txt(combined)
        # The pool overlays /workspace with tmpfs. Keep configuration in the
        # read-only image and explicitly keep discovery/imports in /workspace.
        extra_files["pytest.ini"] = (
            "[pytest]\nminversion = 8.4\n"
            "testpaths = /workspace\npythonpath = /workspace\n"
            "cache_dir = /tmp/patchwork-pytest\naddopts = -ra\n"
        )
    elif runtime == "node":
        dep_file_name = "package.json"
        dep_file_content = generate_package_json(dependencies, name, testing["dependencies"])
        extra_files["jest.config.cjs"] = (
            "module.exports = {\n"
            "  rootDir: '/workspace',\n"
            "  testEnvironment: 'node',\n"
            "  cacheDirectory: '/tmp/patchwork-jest',\n"
            "};\n"
        )
    else:
        raise ValueError(f"Unknown runtime: {runtime}")
        
    return {
        "dockerfile": dockerfile_content,
        "dependency_file_name": dep_file_name,
        "dependency_file_content": dep_file_content,
        "extra_files": extra_files,
        "testing": testing,
    }

def compute_image_content_hash(image_def: dict, context_data: dict | None = None) -> str:
    """
    Hash the exact generated context (templates, manifests, configs and commands).
    Excludes mutable build state, timestamps, logs and temporary paths.
    """
    hash_payload = {
        "runtime": image_def.get("runtime"),
        "context": context_data if context_data is not None else generate_build_context(image_def),
    }
    
    json_str = json.dumps(hash_payload, sort_keys=True)
    return hashlib.sha256(json_str.encode('utf-8')).hexdigest()[:12]

def build_image(image_def: dict) -> dict:
    """
    Orchestrates the full Docker build process using the Docker SDK.
    """
    client = docker.from_env()
    
    # 1. Generate build context
    context_data = generate_build_context(image_def)
    
    name = image_def.get("name", "unknown")
    sanitized_name = re.sub(r'[^a-z0-9-]', '', name.lower()) or "patchwork-image"
    content_hash = compute_image_content_hash(image_def, context_data)
    image_tag = f"patchwork/{sanitized_name}:{content_hash}"
    
    # Check if image already exists to avoid redundant rebuilds
    try:
        client.images.get(image_tag)
        return {
            "success": True,
            "image_tag": image_tag,
            "testing": context_data["testing"],
            "log": "Build skipped: An identical image with this tag already exists based on the content hash.\\n"
        }
    except docker.errors.ImageNotFound:
        pass
    except Exception as e:
        return {
            "success": False,
            "image_tag": None,
            "log": f"Error checking for existing image: {str(e)}\\n"
        }
    
    # 2. Create a temporary build directory
    temp_dir = tempfile.mkdtemp(prefix="patchwork_build_")
    
    build_log = ""
    success = False
    
    try:
        # 3. Write files to temp directory
        dockerfile_path = os.path.join(temp_dir, "Dockerfile")
        with open(dockerfile_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(context_data["dockerfile"])
            
        dep_file_name = context_data.get("dependency_file_name")
        if dep_file_name:
            dep_file_path = os.path.join(temp_dir, dep_file_name)
            with open(dep_file_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(context_data.get("dependency_file_content", ""))
            
        for extra_name, extra_content in context_data.get("extra_files", {}).items():
            extra_path = os.path.join(temp_dir, extra_name)
            with open(extra_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(extra_content)
        
        # 4. Use Docker SDK to build
        image, logs_iterator = client.images.build(
            path=temp_dir,
            tag=image_tag,
            rm=True,
            timeout=600  # 10 minutes timeout
        )
        
        for chunk in logs_iterator:
            if 'stream' in chunk:
                build_log += chunk['stream']
            elif 'error' in chunk:
                build_log += chunk['error']
        
        success = True
        
    except docker.errors.BuildError as e:
        for chunk in e.build_log:
            if 'stream' in chunk:
                build_log += chunk['stream']
            elif 'error' in chunk:
                build_log += chunk['error']
        success = False
        image_tag = None
    except Exception as e:
        build_log += f"\\nUnexpected error during build: {str(e)}\\n"
        success = False
        image_tag = None
    finally:
        # 6. Clean up temp directory
        shutil.rmtree(temp_dir, ignore_errors=True)
        
    # 7. Return result
    return {
        "success": success,
        "image_tag": image_tag,
        "log": build_log,
        "testing": context_data["testing"] if success else None,
    }

