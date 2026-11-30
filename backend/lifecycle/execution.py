"""Trusted controller child: bounded Docker execution and artifact collection.

This module never runs student commands on the host. Only the controller spawns
it, after consumption has committed. The parent owns the wall-clock watchdog.
"""
import ctypes
import io
import json
import logging
import os
import signal
import socket
import tarfile
import time

import docker
from schema.ticketSchema import ExecuteRequest

OUTPUT_LIMIT = 1_048_576
REPORT_LIMIT = 1_048_576
LAYOUT_LABEL = "io.patchwork.workspace-layout"


def stage_archive(req, node_package=None):
    stream = io.BytesIO()
    files = {file.filename: file.content.encode("utf-8") for file in req.files}
    if any(path == "node_modules" or path.startswith("node_modules/") for path in files):
        raise ValueError("node_modules is image-managed; configure dependencies as an admin")
    if node_package is not None:
        files.setdefault("package.json", node_package)
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size, member.mode, member.uid, member.gid = len(content), 0o600, 1000, 1000
            archive.addfile(member, io.BytesIO(content))
        if node_package is not None:
            link = tarfile.TarInfo("node_modules")
            link.type, link.linkname = tarfile.SYMTYPE, "/opt/patchwork/node/node_modules"
            link.uid = link.gid = 1000
            archive.addfile(link)
    return stream.getvalue()


def read_regular_file(container, path, limit):
    chunks, info = container.get_archive(path, chunk_size=16_384)
    data = bytearray()
    try:
        if info.get("linkTarget") or info.get("size", limit + 1) > limit:
            raise ValueError("Artifact is a link or exceeds size limit")
        for chunk in chunks:
            if len(data) + len(chunk) > limit + 65_536:
                raise ValueError("Artifact archive exceeds limit")
            data.extend(chunk)
    finally:
        close = getattr(chunks, "close", None)
        if close:
            close()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        members = archive.getmembers()
        if len(members) != 1 or not members[0].isfile() or members[0].size > limit:
            raise ValueError("Artifact must be one bounded regular file")
        member = members[0]
        if member.name != path.rsplit("/", 1)[-1]:
            raise ValueError("Unexpected artifact archive path")
        return archive.extractfile(member).read(limit + 1)


def upload_workspace(client, docker_id, data):
    """Docker archive PUT rejects read-only rootfs even for writable tmpfs.

    Stream a validated archive to the image's tar as the sandbox UID instead.
    No submission process exists yet; the parent bounds the whole staging step.
    """
    execution = client.api.exec_create(docker_id,
        ["/bin/tar", "-xf", "-", "--no-same-owner", "-C", "/workspace"],
        user="1000:1000", stdin=True, stdout=True, stderr=True)
    attached = client.api.exec_start(execution["Id"], socket=True)
    stream = getattr(attached, "_sock", attached)
    try:
        stream.settimeout(5)
        stream.sendall(data)
        stream.shutdown(socket.SHUT_WR)
        received = 0
        while True:
            chunk = stream.recv(4096)
            if not chunk:
                break
            received += len(chunk)
            if received > 65_536:
                raise RuntimeError("Workspace staging output exceeds limit")
    finally:
        attached.close()
    status = client.api.exec_inspect(execution["Id"])
    if status.get("Running") or status.get("ExitCode") != 0:
        raise RuntimeError("Workspace staging failed")


def collect_report(client, docker_id):
    """Read tmpfs through a sandbox exec; Docker archive GET omits tmpfs data.

    Tar preserves links rather than dereferencing them. The host never extracts
    this archive, and every byte/member/type is bounded and validated below.
    """
    execution = client.api.exec_create(docker_id,
        ["/bin/tar", "-C", "/workspace", "-cf", "-", "--", "test-report.json"],
        user="1000:1000", stdout=True, stderr=True)
    output = client.api.exec_start(execution["Id"], stream=True, demux=True)
    data = bytearray()
    errors = 0
    try:
        for out, err in output:
            if len(data) + len(out or b"") > REPORT_LIMIT + 65_536:
                raise ValueError("Report exceeds archive limit")
            data.extend(out or b"")
            errors += len(err or b"")
            if errors > 8192:
                raise ValueError("Report diagnostic output exceeds limit")
    finally:
        close = getattr(output, "close", None)
        if close:
            close()
    status = client.api.exec_inspect(execution["Id"])
    if status.get("Running"):
        raise RuntimeError("Report collection did not finish")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        members = archive.getmembers()
        if not members and status.get("ExitCode") == 2:
            return None
        if status.get("ExitCode") != 0 or len(members) != 1:
            raise ValueError("Report collection failed")
        member = members[0]
        if member.name != "test-report.json" or not member.isfile() or member.size > REPORT_LIMIT:
            raise ValueError("Report must be one bounded regular file")
        return archive.extractfile(member).read(REPORT_LIMIT + 1)


def execute_child(connection, parent_pid, docker_id, payload):
    client = None
    try:
        # A controller crash must not leave a privileged helper issuing new execs.
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent_pid:
            raise RuntimeError("Controller parent unavailable")
        req = ExecuteRequest.model_validate(payload)
        client = docker.from_env(timeout=5)
        container = client.containers.get(docker_id)
        node_package = None
        if container.labels.get("io.patchwork.runtime") == "node":
            node_package = read_regular_file(container, "/opt/patchwork/node/package.json", 65_536)
        upload_workspace(client, docker_id, stage_archive(req, node_package))
        execution = client.api.exec_create(docker_id, ["/bin/sh", "-c", req.test_command],
                                           user="1000:1000", workdir="/workspace",
                                           environment={"HOME": "/tmp", "TMPDIR": "/tmp"})
        connection.send({"event": "started"})
        started = time.monotonic()
        stdout, stderr, size = bytearray(), bytearray(), 0
        output = client.api.exec_start(execution["Id"], stream=True, demux=True)
        try:
            for out, err in output:
                size += len(out or b"") + len(err or b"")
                if size > OUTPUT_LIMIT:
                    raise ValueError("Execution output exceeds 1 MiB")
                stdout.extend(out or b"")
                stderr.extend(err or b"")
        finally:
            close = getattr(output, "close", None)
            if close:
                close()
        inspected = client.api.exec_inspect(execution["Id"])
        if inspected.get("Running") or inspected.get("ExitCode") is None:
            raise RuntimeError("Execution exit status unavailable")
        result = {"stdout": stdout.decode("utf-8", errors="replace"),
                  "stderr": stderr.decode("utf-8", errors="replace"),
                  "exit_code": inspected["ExitCode"],
                  "metrics": {"execution_time": time.monotonic() - started}, "artifacts": {}}
        connection.send({"event": "collecting"})
        try:
            report = collect_report(client, docker_id)
            if report is not None:
                result["artifacts"]["test-report.json"] = report.decode("utf-8")
        except Exception:
            result["artifact_error"] = "Test report could not be safely collected"
        container.pause()
        # JSON serialization bounds the result and keeps untrusted text as data.
        encoded = json.dumps(result)
        if len(encoded.encode()) > 7 * 1024 * 1024:
            raise ValueError("Encoded execution result exceeds transport limit")
        connection.send({"event": "result", "result": result})
    except BaseException as error:
        logging.getLogger(__name__).exception("Trusted execution helper failed")
        connection.send({"event": "result", "result": {"error": f"Execution failed: {type(error).__name__}"}})
    finally:
        if client is not None:
            client.close()
        connection.close()
