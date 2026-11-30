"""Single-host execution lifecycle. Redis is policy/index, never freshness proof."""
import logging
import multiprocessing
import os
import threading
import time
import uuid

import docker
from lifecycle.execution import execute_child, LAYOUT_LABEL
from lifecycle.ledger import LedgerError
from schema.ticketSchema import ExecuteRequest
from services.submission_policy import authorize_submission
from storage.pool_defs import list_pool_defs

LOG = logging.getLogger(__name__)
MANAGED = "io.patchwork.managed"
LEDGER = "io.patchwork.ledger"
RESERVATION = "io.patchwork.reservation"


class Controller:
    def __init__(self, ledger, docker_client, host_capacity=8, warm_target=2):
        if not 1 <= host_capacity <= 64 or not 0 <= warm_target <= 10:
            raise ValueError("Invalid controller capacity")
        self.ledger, self.docker = ledger, docker_client
        self.host_capacity, self.warm_target = host_capacity, warm_target
        self.lock = threading.RLock()
        self.ready = False
        self.stopping = threading.Event()
        self.generation = uuid.uuid4().hex

    def check_daemon(self):
        self.ledger.bind_daemon(self.docker.info().get("ID"))

    def row(self, reservation):
        return next(row for row in self.ledger.records() if row["reservation"] == reservation)

    def destroy(self, reservation):
        """Capacity remains charged unless exact-object absence is confirmed."""
        with self.lock:
            row = self.row(reservation)
            if row["state"] == "destroyed":
                return True
            self.ledger.quarantine(reservation, "Destruction pending verification")
        try:
            self.check_daemon()
            docker_id = row["docker_id"]
            if not docker_id:
                # A timed-out create can finish late. Absence by name alone is not
                # proof that the create failed. Retain this reservation if absent.
                container = self.docker.containers.get(row["name"])
                if container.labels.get(RESERVATION) != reservation or container.labels.get(LEDGER) != self.ledger.identity:
                    raise LedgerError("Uncertain container identity")
                docker_id = container.id
                self.ledger.bind_container(reservation, docker_id)
            try:
                container = self.docker.containers.get(docker_id)
                if container.labels.get(LEDGER) != self.ledger.identity or container.labels.get(RESERVATION) != reservation:
                    raise LedgerError("Container ownership mismatch")
                container.remove(force=True, v=True)
            except docker.errors.NotFound:
                pass
            try:
                self.docker.containers.get(docker_id)
            except docker.errors.NotFound:
                with self.lock:
                    if self.row(reservation)["state"] != "destroyed":
                        self.ledger.mark_destroyed(reservation)
                return True
            raise LedgerError("Container still exists after removal")
        except Exception as error:
            LOG.warning("Container %s remains quarantined: %s", reservation, type(error).__name__)
            return False

    def recover(self):
        self.ready = False
        self.check_daemon()
        rows = self.ledger.records()
        known = {row["reservation"]: row for row in rows}
        containers = self.docker.containers.list(all=True, filters={"label": f"{MANAGED}=execution"})
        for container in containers:
            row = known.get(container.labels.get(RESERVATION))
            if container.labels.get(LEDGER) != self.ledger.identity or row is None or row["state"] == "destroyed":
                raise LedgerError("Unaccounted execution container; offline recovery required")
            if row["docker_id"] and container.id != row["docker_id"]:
                raise LedgerError("Execution identity mismatch")
        # Never adopt pre-restart containers as fresh, even if recorded idle.
        for row in rows:
            if row["state"] != "destroyed":
                if not self.destroy(row["reservation"]):
                    raise LedgerError("Recovery destruction unresolved; admission remains closed")
        self.ready = True

    def provision(self, pool):
        with self.lock:
            if not self.ready or self.stopping.is_set():
                raise LedgerError("Controller unavailable")
            self.check_daemon()
            image = self.docker.images.get(pool["image_tag"])
            config = image.attrs.get("Config", {})
            runtime = (image.labels or {}).get("io.patchwork.runtime")
            if runtime not in ("node", "python") or config.get("Volumes"):
                raise LedgerError("Image requires a supported runtime and no persistent volumes")
            if runtime == "node" and (image.labels or {}).get(LAYOUT_LABEL) != "2":
                raise LedgerError("Node image must be rebuilt for isolated writable workspaces")
            name = f"patchwork-exec-{uuid.uuid4().hex}"
            token = self.ledger.reserve(pool["image_tag"], pool["max_containers"], name, self.host_capacity)
            try:
                container = self.docker.containers.create(
                    image.id, name=name, entrypoint=["/bin/sh", "-c"], command=["exec tail -f /dev/null"],
                    user="1000:1000", working_dir="/workspace", detach=True,
                    read_only=True, network_mode="none", cap_drop=["ALL"],
                    security_opt=["no-new-privileges:true"], mem_limit="256m", memswap_limit="256m",
                    nano_cpus=1_000_000_000, pids_limit=256, init=True,
                    restart_policy={"Name": "no"},
                    tmpfs={"/workspace": "rw,nosuid,nodev,size=64m,uid=1000,gid=1000,mode=0700",
                           "/tmp": "rw,nosuid,nodev,size=64m,uid=1000,gid=1000,mode=0700"},
                    log_config=docker.types.LogConfig(type="none"),
                    labels={MANAGED: "execution", LEDGER: self.ledger.identity,
                            RESERVATION: token, "io.patchwork.runtime": runtime})
                self.ledger.bind_container(token, container.id)
                container.start()
                container.reload()
                if container.status != "running":
                    raise LedgerError("Warm container did not start")
                self.ledger.publish(token, container.id)
                return token
            except BaseException:
                self.destroy(token)
                raise

    def execute(self, payload):
        req = ExecuteRequest.model_validate(payload)
        started = time.monotonic()
        with self.lock:
            if not self.ready or self.stopping.is_set():
                raise LedgerError("Controller unavailable")
            pool = authorize_submission(req)
            self.check_daemon()
            idle = [row for row in self.ledger.records() if row["image"] == req.image_tag and row["state"] == "idle"]
            if not idle:
                self.provision(pool)
            allocation = self.ledger.claim(req.image_tag, str(req.idempotency_key), self.generation,
                                           time.time() + req.limits.timeout_seconds + 20)
        result, process = {"error": "Execution did not complete"}, None
        receiver = sender = None
        try:
            context = multiprocessing.get_context("spawn")
            receiver, sender = context.Pipe(duplex=False)
            container = self.docker.containers.get(allocation["docker_id"])
            # SDK 7.2's public update_container omits PidsLimit. Send only these
            # controller-owned Engine fields, then verify the effective config.
            limits = {"Memory": req.limits.memory_mb * 1024 * 1024,
                      "MemorySwap": req.limits.memory_mb * 1024 * 1024,
                      "PidsLimit": req.limits.pids_limit, "NanoCpus": 1_000_000_000}
            response = self.docker.api._post_json(
                self.docker.api._url("/containers/{0}/update", allocation["docker_id"]), data=limits)
            self.docker.api._raise_for_status(response)
            container.reload()
            if any(container.attrs.get("HostConfig", {}).get(key) != value for key, value in limits.items()):
                raise LedgerError("Execution resource limits could not be verified")
            process = context.Process(target=execute_child,
                                      args=(sender, os.getpid(), allocation["docker_id"], req.model_dump(mode="json")), daemon=True)
            process.start()
            sender.close()
            deadline = time.monotonic() + 15  # bounded staging/startup
            executing = False
            while not self.stopping.is_set():
                if time.monotonic() >= deadline:
                    result = {"error": "Execution timed out", "timed_out": True}
                    break
                if receiver.poll(0.05):
                    message = receiver.recv()
                    if message["event"] == "started" and not executing:
                        executing = True
                        deadline = time.monotonic() + req.limits.timeout_seconds
                    elif message["event"] == "collecting" and executing:
                        deadline = time.monotonic() + 5
                    elif message["event"] == "result":
                        result = message["result"]
                        break
                elif not process.is_alive():
                    break
        except Exception as error:
            result = {"error": f"Execution controller failed: {type(error).__name__}"}
        finally:
            # Kill the trusted client helper too: no late exec may race teardown.
            if process is not None and process.pid is not None:
                if process.is_alive():
                    process.kill()
                process.join(timeout=5)
            if receiver is not None:
                receiver.close()
            if sender is not None:
                sender.close()
            destroyed = self.destroy(allocation["reservation"])
            if not destroyed:
                result["error"] = "Container destruction is unverified; container quarantined"
            result.setdefault("metrics", {})["total_worker_time"] = time.monotonic() - started
            result["cleanup_verified"] = destroyed
        return result

    def maintain(self):
        """One controller owns replenishment, draining and uncertain teardown."""
        if not self.ready:
            self.recover()
        # Reap even when Redis cannot supply pool policy.
        for row in self.ledger.records():
            if row["state"] in ("quarantined", "cleaning") or (row["state"] == "busy" and row["deadline"] < time.time()):
                self.destroy(row["reservation"])
        pools = list_pool_defs()
        with self.lock:
            by_image = {}
            for pool in pools:
                if pool["image_tag"] in by_image:
                    raise LedgerError("Duplicate pool image")
                by_image[pool["image_tag"]] = pool
            for row in self.ledger.records():
                if row["state"] in ("quarantined", "cleaning", "provisioning"):
                    self.destroy(row["reservation"])
                elif row["state"] == "busy" and row["deadline"] < time.time():
                    self.destroy(row["reservation"])
                elif row["state"] == "idle":
                    pool = by_image.get(row["image"])
                    rows = [r for r in self.ledger.records() if r["image"] == row["image"] and r["state"] != "destroyed"]
                    if not pool or pool.get("status") != "active" or len(rows) > pool["max_containers"]:
                        self.destroy(row["reservation"])
            for pool in pools:
                if pool.get("status") != "active":
                    continue
                rows = [r for r in self.ledger.records() if r["image"] == pool["image_tag"] and r["state"] != "destroyed"]
                needed = min(self.warm_target - sum(r["state"] == "idle" for r in rows), pool["max_containers"] - len(rows))
                for _ in range(max(0, needed)):
                    self.provision(pool)

    def shutdown(self):
        self.stopping.set()
        self.ready = False
        for row in self.ledger.records():
            if row["state"] != "destroyed":
                self.destroy(row["reservation"])
