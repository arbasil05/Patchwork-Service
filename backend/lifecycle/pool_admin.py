"""Admin pool operations executed only inside the lifecycle authority."""
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from storage import pool_defs
from storage.image_defs import list_image_defs
from config.settings import settings


class PoolOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["list", "available", "get", "create", "scale", "suspend", "activate", "delete", "containers", "remove_container"]
    name: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_-]*$")
    image_tag: str = Field(default="", max_length=256)
    max_containers: int = Field(default=0, ge=0, le=10, strict=True)
    container_id: str = Field(default="", max_length=128, pattern=r"^[A-Za-z0-9_-]*$")
    force: bool = Field(default=False, strict=True)


class AdminError(ValueError):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail
        super().__init__(detail)


def handle(controller, payload):
    operation = PoolOperation.model_validate(payload)
    try:
        with controller.lock:
            if not controller.ready or controller.stopping.is_set():
                raise AdminError(503, "Lifecycle controller is unavailable")
            return {"ok": True, "data": perform(controller, operation)}
    except AdminError as error:
        return {"ok": False, "status": error.status, "detail": error.detail}


def snapshot(controller, pool):
    rows = [row for row in controller.ledger.records() if row["image"] == pool["image_tag"] and row["state"] != "destroyed"]
    free = sum(row["state"] == "idle" for row in rows)
    return {**pool, "total": len(rows), "free": free, "occupied": len(rows) - free,
            "quarantined": sum(row["state"] == "quarantined" for row in rows)}


def perform(controller, op):
    pools = pool_defs.list_pool_defs()
    if op.action == "list":
        return [snapshot(controller, pool) for pool in pools]
    if op.action == "available":
        tags = {pool["image_tag"] for pool in pools}
        result = [{"image_tag": tag.strip(), "display_name": tag.strip(), "runtime": None,
                   "is_default": True, "already_pooled": tag.strip() in tags}
                  for tag in settings.SUPPORTED_IMAGES.split(",") if tag.strip()]
        for image in list_image_defs():
            tag = image.get("image_tag")
            if image.get("status") == "success" and tag and not any(row["image_tag"] == tag for row in result):
                result.append({"image_tag": tag, "display_name": image["name"], "runtime": image.get("runtime"),
                               "is_default": False, "already_pooled": tag in tags})
        return result
    pool = pool_defs.get_pool_def(op.name)
    if op.action == "create":
        if not op.name or not op.image_tag:
            raise AdminError(400, "Pool name and image tag are required")
        if pool or any(row["image_tag"] == op.image_tag for row in pools):
            raise AdminError(409, "Pool name or image is already managed")
        image = controller.docker.images.get(op.image_tag)
        if (image.labels or {}).get("io.patchwork.runtime") not in ("python", "node"):
            raise AdminError(400, "Image requires Patchwork runtime metadata")
        pool = pool_defs.save_pool_def(op.name, op.image_tag, op.max_containers)
        return snapshot(controller, pool)
    if pool is None:
        raise AdminError(404, "Pool not found")
    rows = [row for row in controller.ledger.records() if row["image"] == pool["image_tag"] and row["state"] != "destroyed"]
    if op.action in ("get", "scale", "suspend", "activate"):
        if op.action == "scale":
            pool = pool_defs.update_pool_def(op.name, {"max_containers": op.max_containers})
        elif op.action in ("suspend", "activate"):
            pool = pool_defs.update_pool_def(op.name, {"status": "suspended" if op.action == "suspend" else "active"})
        return snapshot(controller, pool)
    if op.action == "delete":
        if pool.get("is_default"):
            raise AdminError(400, "Default pools cannot be deleted")
        if any(row["state"] == "busy" for row in rows):
            raise AdminError(409, "Pool has active executions")
        # Persist suspension first; failed deletion cannot race a new claim.
        pool_defs.update_pool_def(op.name, {"status": "suspended"})
        if not all([controller.destroy(row["reservation"]) for row in rows]):
            raise AdminError(503, "Pool remains suspended; destruction is unresolved")
        pool_defs.delete_pool_def(op.name)
        return None
    if op.action == "remove_container":
        matches = [row for row in rows if op.container_id and (row["name"] == op.container_id or
                   (row["docker_id"] and row["docker_id"].startswith(op.container_id)))]
        if len(matches) != 1:
            raise AdminError(404, "Container identity is missing or ambiguous")
        row = matches[0]
        if row["state"] == "busy" and not op.force:
            raise AdminError(409, "Container is busy; force=true is required")
        if not controller.destroy(row["reservation"]):
            raise AdminError(503, "Container remains quarantined")
        return None
    if op.action == "containers":
        containers = []
        for row in rows:
            info = {"id": (row["docker_id"] or row["reservation"])[:12], "name": row["name"], "state": row["state"],
                    "memory_used_bytes": None, "memory_limit_bytes": None, "started_at": None}
            # Metrics are best effort; ledger state always remains visible.
            if row["docker_id"]:
                try:
                    container = controller.docker.containers.get(row["docker_id"])
                    info["started_at"] = container.attrs.get("State", {}).get("StartedAt")
                    info["memory_limit_bytes"] = container.attrs.get("HostConfig", {}).get("Memory")
                    stats = container.stats(stream=False).get("memory_stats", {})
                    cache = stats.get("stats", {})
                    info["memory_used_bytes"] = max(0, stats.get("usage", 0) - cache.get("inactive_file", cache.get("total_inactive_file", 0)))
                except Exception:
                    pass
            containers.append(info)
        return {"pool": snapshot(controller, pool), "containers": containers}
    raise AdminError(400, "Unsupported operation")
