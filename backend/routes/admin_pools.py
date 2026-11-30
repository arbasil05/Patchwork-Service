"""Admin HTTP contracts; Docker and lifecycle state belong to the controller."""
from fastapi import APIRouter, Depends, HTTPException
from dependencies.auth import get_current_admin
from lifecycle.client import request
from schema.poolSchema import PoolCreate, PoolPatch, PoolOut, AvailableImage, PoolDetailOut

router = APIRouter(prefix="/admin/pools", tags=["admin_pools"])


def call(action, **payload):
    try:
        response = request("admin", "pool", {"action": action, **payload})
    except Exception as error:
        raise HTTPException(503, "Lifecycle controller unavailable") from error
    if not response.get("ok"):
        raise HTTPException(response.get("status", 503), response.get("detail", "Pool operation failed"))
    return response.get("data")


@router.get("", response_model=list[PoolOut])
def get_all_pools(admin: str = Depends(get_current_admin)):
    return call("list")


@router.get("/available-images", response_model=list[AvailableImage])
def get_available_images(admin: str = Depends(get_current_admin)):
    return call("available")


@router.post("", response_model=PoolOut, status_code=201)
def create_pool(payload: PoolCreate, admin: str = Depends(get_current_admin)):
    return call("create", **payload.model_dump())


@router.get("/{name}", response_model=PoolOut)
def get_pool(name: str, admin: str = Depends(get_current_admin)):
    return call("get", name=name)


@router.patch("/{name}", response_model=PoolOut)
def scale_pool(name: str, payload: PoolPatch, admin: str = Depends(get_current_admin)):
    return call("scale", name=name, max_containers=payload.max_containers)


@router.post("/{name}/suspend", response_model=PoolOut)
def suspend_pool(name: str, admin: str = Depends(get_current_admin)):
    return call("suspend", name=name)


@router.post("/{name}/activate", response_model=PoolOut)
def activate_pool(name: str, admin: str = Depends(get_current_admin)):
    return call("activate", name=name)


@router.delete("/{name}", status_code=204)
def delete_pool(name: str, admin: str = Depends(get_current_admin)):
    call("delete", name=name)


@router.get("/{name}/containers", response_model=PoolDetailOut)
def get_pool_containers(name: str, admin: str = Depends(get_current_admin)):
    return call("containers", name=name)


@router.delete("/{name}/containers/{container_id}", status_code=204)
def delete_pool_container(name: str, container_id: str, force: bool = False,
                          admin: str = Depends(get_current_admin)):
    call("remove_container", name=name, container_id=container_id, force=force)
