"""Opt-in real Docker/Redis tests. Run only with run_local.ps1.

The runner records and removes only exact IDs created in this invocation. Existing
resources found by labels are never adopted or deleted by test cleanup.
"""
import json
import os
from pathlib import Path
import sys
import time
import hashlib
import subprocess
import threading
from uuid import uuid4

import docker
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lifecycle.controller import Controller
from lifecycle.ledger import Ledger, LedgerError
from schema.ticketSchema import ExecuteRequest
from storage.pool_defs import save_pool_def


def main():
    if os.environ.get("PATCHWORK_LOCAL_TEST_RUN") is None:
        raise RuntimeError("Explicit disposable test run required")
    client = docker.from_env(timeout=5)
    if client.containers.list(all=True, filters={"label": "io.patchwork.managed=execution"}):
        raise RuntimeError("Existing managed execution containers present; refusing shared-daemon recovery tests")
    state = Path("/state")
    state.chmod(0o700)
    Ledger.initialize(str(state / "ledger.sqlite3"))
    ledger = Ledger(str(state / "ledger.sqlite3"))
    controller = Controller(ledger, client, host_capacity=2, warm_target=1)
    controller.recover()
    tag = os.environ["PATCHWORK_TEST_IMAGE"]
    save_pool_def("local-test", tag, 2)
    results = []
    created = set()
    # Track IDs at create response, independently of ledger and labels. Teardown
    # never enumerates arbitrary containers and deletes by name/prefix/label.
    original_create = client.api.create_container
    def create(*args, **kwargs):
        response = original_create(*args, **kwargs)
        created.add(response["Id"])
        Path("/results/execution-ids.json").write_text(json.dumps(sorted(created)))
        return response
    client.api.create_container = create

    def check(name, action):
        if os.environ.get("PATCHWORK_TEST_GROUP") == "restart" and "SIGKILL" not in name:
            return
        if os.environ.get("PATCHWORK_TEST_GROUP") == "recovery" and not any(word in name for word in ("API", "failure", "restart", "reconciliation")):
            return
        try:
            detail = action()
            results.append({"test": name, "status": "PASS", "detail": detail})
        except Exception as error:
            results.append({"test": name, "status": "FAIL", "detail": f"{type(error).__name__}: {error}"})
        print(json.dumps(results[-1]), flush=True)

    def submit(code, timeout=5, memory=128, pids=32):
        request = ExecuteRequest(idempotency_key=uuid4(), image_tag=tag,
                                 files=[{"filename": "main.js", "content": code}], test_command="node main.js",
                                 limits={"timeout_seconds": timeout, "memory_mb": memory, "pids_limit": pids})
        result = controller.execute(request.model_dump(mode="json"))
        assert result["cleanup_verified"], result
        row = next(row for row in ledger.records() if row["attempt"] == str(request.idempotency_key))
        assert row["consumed"] == 1 and row["state"] == "destroyed", row
        try:
            client.containers.get(row["docker_id"])
        except docker.errors.NotFound:
            pass
        else:
            raise AssertionError("Execution container still exists")
        return result, row

    try:
        environment = {"kernel": os.uname().release, "docker": client.version()["Version"],
                       "cpus": client.info()["NCPU"], "docker_memory": client.info()["MemTotal"],
                       "ledger_free_bytes": os.statvfs(state).f_bavail * os.statvfs(state).f_frsize,
                       "redis": "private test-redis:6379; no published ports"}
        Path("/results/environment.json").write_text(json.dumps(environment, indent=2))
        def normal():
            result, row = submit("const fs=require('fs');console.log('stdout-marker');console.error('stderr-marker');fs.writeFileSync('test-report.json',JSON.stringify({passed:1}));process.exitCode=7;")
            assert result.get("exit_code") == 7, result
            assert result["stdout"] == "stdout-marker\n" and result["stderr"] == "stderr-marker\n", result
            assert "test-report.json" in result.get("artifacts", {}), result
            assert json.loads(result["artifacts"]["test-report.json"]) == {"passed": 1}, result
            assert result["metrics"]["total_worker_time"] > 0
            return {"docker_id": row["docker_id"], "cleanup_verified": True}
        check("stdout/stderr/exit/report/timing/destruction", normal)

        def isolation():
            a, row_a = submit("const fs=require('fs');fs.writeFileSync('/workspace/unique-A','secret');fs.writeFileSync('/tmp/unique-A','secret');fs.writeFileSync('test-report.json','old-report');")
            b, row_b = submit("const fs=require('fs');for(const p of ['/workspace/unique-A','/tmp/unique-A','/workspace/test-report.json'])if(fs.existsSync(p))throw Error('stale '+p);console.log('isolated');")
            assert b.get("exit_code") == 0 and b["stdout"] == "isolated\n", b
            assert row_a["docker_id"] != row_b["docker_id"]
            assert "test-report.json" not in b["artifacts"], b
            return {"a": row_a["docker_id"], "b": row_b["docker_id"]}
        check("fresh identity and workspace/tmp/report isolation", isolation)

        def background():
            result, row = submit("const cp=require('child_process');cp.spawn(process.execPath,['-e',\"setInterval(()=>require('fs').appendFileSync('/tmp/background','x'),100)\"],{detached:true,stdio:'ignore'}).unref();setInterval(()=>{},1000);", timeout=1)
            assert result.get("timed_out"), result
            assert result["metrics"]["total_worker_time"] < 20, result
            return {"destroyed_container": row["docker_id"], "timeout": True}
        check("timeout with detached background process", background)

        def security():
            result, _ = submit("const fs=require('fs');if(process.getuid()===0)throw Error('root');for(const p of ['/var/run/docker.sock','/run/docker.sock','/state/ledger.sqlite3'])if(fs.existsSync(p))throw Error('exposed '+p);let denied=false;try{fs.writeFileSync('/etc/patchwork-test','x')}catch(e){denied=true}if(!denied)throw Error('rootfs writable');require('net').connect({host:'1.1.1.1',port:443}).on('error',()=>{console.log('network denied');process.exit(0)});", timeout=3)
            assert result.get("exit_code") == 0 and "network denied" in result.get("stdout", ""), result
            return "Non-root; no Docker socket/ledger; read-only root; outbound connection denied"
        check("filesystem/user/network boundaries", security)

        def limits():
            code = "const fs=require('fs');console.log(JSON.stringify({cpu:fs.readFileSync('/sys/fs/cgroup/cpu.max','utf8').trim(),mem:fs.readFileSync('/sys/fs/cgroup/memory.max','utf8').trim(),pids:fs.readFileSync('/sys/fs/cgroup/pids.max','utf8').trim()}));"
            result, _ = submit(code, memory=64, pids=16)
            assert result.get("exit_code") == 0, result
            values = json.loads(result["stdout"])
            assert int(values["mem"]) == 64 * 1024 * 1024 and int(values["pids"]) == 16, values
            quota, period = map(int, values["cpu"].split())
            assert quota / period <= 1, values
            return values
        check("kernel cgroup CPU/memory/PID limits", limits)

        def output_limit():
            result, _ = submit("process.stdout.write('x'.repeat(1100000));")
            assert result.get("error") == "Execution failed: ValueError", result
            return "Oversized output rejected; destruction verified"
        check("output limit", output_limit)

        def workspace_limit():
            result, _ = submit("const fs=require('fs');let denied=false;const fd=fs.openSync('/workspace/full','w');try{for(let i=0;i<66;i++)fs.writeSync(fd,Buffer.alloc(1024*1024))}catch(e){denied=e.code==='ENOSPC'}finally{fs.closeSync(fd)}if(!denied)throw Error('workspace unbounded');console.log('bounded');")
            assert result.get("exit_code") == 0 and result.get("stdout") == "bounded\n", result
            return "64 MiB tmpfs rejected further writes"
        check("workspace storage ceiling", workspace_limit)

        def memory_limit():
            result, _ = submit("const b=Buffer.alloc(100*1024*1024,1);setTimeout(()=>console.log(b.length),2000);", memory=64)
            assert result.get("exit_code") == 137, result
            return "64 MiB cgroup terminated controlled 100 MiB allocation (exit 137)"
        check("controlled memory exhaustion", memory_limit)

        def api_worker():
            from config.settings import settings
            from lifecycle.rpc import RoleServer
            from routes import tickets
            from services.request_limits import SubmissionBodyLimit
            credential = uuid4().hex + uuid4().hex
            settings.AUTH_MODE = "api_key"
            settings.EXECUTION_API_KEY_HASHES = {"local-test": hashlib.sha256(credential.encode()).hexdigest()}
            directory = Path("/tmp/local-test-sockets")
            directory.mkdir(mode=0o755)
            server = RoleServer(str(directory / "submission.sock"), "submission", 10001, {"execute": controller.execute})
            server.daemon_threads = False
            server.block_on_close = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            env = {**os.environ, "PATCHWORK_CONTROLLER_UID": "0", "PATCHWORK_SUBMISSION_SOCKET": str(directory / "submission.sock")}
            def drop_identity():
                os.setgroups([])
                os.setgid(10001)
                os.setuid(10001)
            worker = subprocess.Popen([sys.executable, "-B", "/src/worker/run_worker.py", "--role", "submission"],
                                      env=env, preexec_fn=drop_identity, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            app = FastAPI()
            app.include_router(tickets.router)
            app.add_middleware(SubmissionBodyLimit)
            try:
                with TestClient(app) as api:
                    payload = {"idempotency_key": str(uuid4()), "image_tag": tag,
                               "files": [{"filename": "main.js", "content": "console.log('api-ok')"}], "test_command": "node main.js"}
                    assert api.post("/v1/execute", json=payload).status_code == 401
                    headers = {"X-API-Key": credential}
                    invalid = {**payload, "files": [{"filename": "../escape", "content": ""}]}
                    assert api.post("/v1/execute", json=invalid, headers=headers).status_code == 422
                    assert api.post("/v1/execute", content=b"x" * (4*1024*1024+1), headers=headers).status_code == 413
                    response = api.post("/v1/execute", json=payload, headers=headers)
                    assert response.status_code == 202, response.text
                    assert api.post("/v1/execute", json=payload, headers=headers).json()["job_id"] == payload["idempotency_key"]
                    deadline = time.monotonic() + 35
                    while time.monotonic() < deadline:
                        response = api.get("/v1/status/" + payload["idempotency_key"], headers=headers)
                        data = response.json()
                        if data["status"] in ("completed", "failed", "timeout"):
                            break
                        time.sleep(0.2)
                    assert data["status"] == "completed" and data["stdout"] == "api-ok\n" and data["cleanup_verified"], data
                    row = next(row for row in ledger.records() if row["attempt"] == payload["idempotency_key"])
                    assert row["state"] == "destroyed"
                    payload["idempotency_key"] = str(uuid4())
                    payload["files"][0]["content"] = "setInterval(()=>{},1000)"
                    payload["limits"] = {"timeout_seconds": 2, "memory_mb": 128, "pids_limit": 32}
                    assert api.post("/v1/execute", json=payload, headers=headers).status_code == 202
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        rows = [r for r in ledger.records() if r["attempt"] == payload["idempotency_key"]]
                        if rows and rows[0]["state"] == "busy":
                            break
                        time.sleep(0.1)
                    assert rows and rows[0]["state"] == "busy", "Worker never acquired execution"
                    worker.kill()
                    worker.wait(timeout=5)
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        row = next(r for r in ledger.records() if r["attempt"] == payload["idempotency_key"])
                        if row["state"] == "destroyed":
                            break
                        time.sleep(0.2)
                    assert row["state"] == "destroyed", row
                    return "Real Redis/RQ/API/socket completed; killed worker did not prevent controller timeout/destruction"
            finally:
                worker.terminate()
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()
                server.shutdown()
                server.server_close()
                thread.join()
        check("API authentication/validation/Redis/RQ/socket/results", api_worker)

        def ledger_failure():
            missing = state / "missing.sqlite3"
            try:
                Ledger(str(missing))
            except FileNotFoundError:
                pass
            else:
                raise AssertionError("Missing ledger accepted")
            corrupt = state / "corrupt.sqlite3"
            corrupt.write_bytes(b"not sqlite")
            corrupt.chmod(0o600)
            import sqlite3
            try:
                Ledger(str(corrupt))
            except sqlite3.DatabaseError:
                return "Missing/corrupt private test ledgers refused"
            raise AssertionError("Corrupt ledger accepted")
        check("ledger failure closes admission", ledger_failure)

        def destruction_failure():
            pool = {"image_tag": tag, "max_containers": 2}
            token = controller.provision(pool)
            allocation = ledger.claim(tag, uuid4().hex, controller.generation, time.time()+30)
            delete = client.api._delete
            def reject(url, *args, **kwargs):
                if "/containers/" + allocation["docker_id"] in url:
                    raise docker.errors.APIError("Injected test deletion failure")
                return delete(url, *args, **kwargs)
            try:
                client.api._delete = reject
                assert not controller.destroy(token)
                assert controller.row(token)["state"] == "quarantined"
                client.containers.get(allocation["docker_id"])
                try:
                    ledger.claim(tag, uuid4().hex, controller.generation, time.time()+30)
                except LedgerError:
                    pass
                else:
                    raise AssertionError("Quarantined container reacquired")
            finally:
                client.api._delete = delete
            assert controller.destroy(token)
            return "Injected delete API error on real container retained quarantine; retry verified destruction"
        check("destruction failure quarantine and retry", destruction_failure)

        def redis_failure():
            token = controller.provision({"image_tag": tag, "max_containers": 2})
            ledger.quarantine(token, "test")
            redis_container = client.containers.get(os.environ["PATCHWORK_TEST_REDIS_ID"])
            from redis.exceptions import RedisError
            try:
                redis_container.stop(timeout=2)
                try:
                    controller.maintain()
                except RedisError:
                    pass
                else:
                    raise AssertionError("Redis policy failure was ignored")
                assert controller.row(token)["state"] == "destroyed"
                req = ExecuteRequest(idempotency_key=uuid4(), image_tag=tag, files=[{"filename":"main.js","content":""}], test_command="node main.js")
                try:
                    controller.execute(req.model_dump(mode="json"))
                except RedisError:
                    pass
                else:
                    raise AssertionError("Allocation admitted without Redis policy")
            finally:
                redis_container.start()
                from storage.pool_defs import redis_client
                for _ in range(50):
                    try:
                        if redis_client.ping():
                            break
                    except RedisError:
                        time.sleep(0.1)
                save_pool_def("local-test", tag, 2)
            return "Stopped only test Redis: existing teardown continued; new execution refused"
        check("Redis failure preserves cleanup and denies allocation", redis_failure)

        def controller_restart():
            directory = Path("/tmp/restart-sockets")
            directory.mkdir(mode=0o755)
            command = [sys.executable, "-B", "-m", "lifecycle", "--ledger", str(state/"ledger.sqlite3"),
                       "--submission-uid", "10001", "--build-uid", "10002", "--admin-uid", "10003",
                       "--socket-directory", str(directory), "--capacity", "2", "--warm-target", "0"]
            log = open("/results/controller-restart.log", "w")
            service = caller = None
            def wait_socket(previous=None):
                import socket
                deadline = time.monotonic()+30
                path = directory/"submission.sock"
                while time.monotonic()<deadline:
                    if service.poll() is not None:
                        raise AssertionError("Test controller exited; see controller-restart.log")
                    if path.exists():
                        try:
                            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                                probe.settimeout(0.5)
                                probe.connect(str(path))
                                probe.sendall(b"{}\n")
                                if probe.recv(1):
                                    return path.stat().st_ino
                        except (OSError, TimeoutError):
                            pass
                    time.sleep(0.1)
                raise AssertionError("Test controller socket unavailable")
            env = {**os.environ, "PATCHWORK_CONTROLLER_UID":"0", "PATCHWORK_SUBMISSION_SOCKET":str(directory/"submission.sock")}
            request_code = "import json,sys;from lifecycle.client import request;print(json.dumps(request('submission','execute',json.load(sys.stdin))))"
            def drop():
                os.setgroups([]); os.setgid(10001); os.setuid(10001)
            def call(payload):
                proc = subprocess.Popen([sys.executable,"-B","-c",request_code], env=env, preexec_fn=drop,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True)
                proc.stdin.write(json.dumps(payload)); proc.stdin.close()
                return proc
            try:
                service = subprocess.Popen(command, stdout=log, stderr=log)
                inode = wait_socket()
                payload = ExecuteRequest(idempotency_key=uuid4(),image_tag=tag,files=[{"filename":"main.js","content":"setInterval(()=>{},1000)"}],test_command="node main.js",limits={"timeout_seconds":30,"memory_mb":128,"pids_limit":32}).model_dump(mode="json")
                caller = call(payload)
                deadline = time.monotonic()+30
                running = False
                while time.monotonic()<deadline:
                    rows = [r for r in ledger.records() if r["attempt"]==payload["idempotency_key"]]
                    if rows:
                        created.add(rows[0]["docker_id"])
                        top = client.containers.get(rows[0]["docker_id"]).top(ps_args="-eo pid,args")
                        if "node main.js" in json.dumps(top):
                            running = True; break
                    time.sleep(0.1)
                assert running, "Student code did not start"
                service.kill(); service.wait(timeout=5)
                caller.wait(timeout=10)
                service = subprocess.Popen(command, stdout=log, stderr=log)
                wait_socket(inode)
                old = next(r for r in ledger.records() if r["attempt"]==payload["idempotency_key"])
                assert old["state"]=="destroyed", old
                payload["idempotency_key"] = str(uuid4())
                payload["files"][0]["content"] = "console.log('after-restart')"
                caller = call(payload)
                caller.wait(timeout=30)
                result = json.loads(caller.stdout.read())
                assert result.get("cleanup_verified") and result.get("stdout")=="after-restart\n", result
                new = next(r for r in ledger.records() if r["attempt"]==payload["idempotency_key"])
                created.add(new["docker_id"])
                assert new["docker_id"] != old["docker_id"]
                return "SIGKILL during real node execution; restarted controller destroyed interrupted identity and executed fresh submission"
            finally:
                if caller is not None and caller.poll() is None:
                    caller.kill(); caller.wait()
                if service is not None and service.poll() is None:
                    service.terminate()
                    try: service.wait(timeout=15)
                    except subprocess.TimeoutExpired: service.kill(); service.wait()
                for row in ledger.records():
                    if row["docker_id"]:
                        created.add(row["docker_id"])
                Path("/results/execution-ids.json").write_text(json.dumps(sorted(created)))
                log.close()
        check("controller SIGKILL/restart recovery", controller_restart)

        def replenish_recover():
            controller.maintain()
            idle = [row for row in ledger.records() if row["state"] == "idle"]
            assert len(idle) == 1, idle
            old_id = idle[0]["docker_id"]
            controller.recover()
            assert all(row["state"] == "destroyed" for row in ledger.records())
            controller.maintain()
            replacement = [row for row in ledger.records() if row["state"] == "idle"]
            assert len(replacement) == 1 and replacement[0]["docker_id"] != old_id
            return "Warm capacity replenished; startup recovery retired old idle identity"
        check("warm replenishment and reconciliation", replenish_recover)
    finally:
        for docker_id in created:
            try:
                client.containers.get(docker_id).remove(force=True, v=True)
            except docker.errors.NotFound:
                pass
        Path("/results/results.json").write_text(json.dumps(results, indent=2))
        client.close()
    return int(any(row["status"] == "FAIL" for row in results))


if __name__ == "__main__":
    sys.exit(main())
