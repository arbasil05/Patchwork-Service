"""Shared admission policy for API and controller. No Docker authority here."""
from pydantic import HttpUrl, TypeAdapter
from config.settings import settings
from storage.pool_defs import list_pool_defs


def validate_callback(url):
    if url is None:
        return
    parsed = TypeAdapter(HttpUrl).validate_python(url)
    allowed = {str(TypeAdapter(HttpUrl).validate_python(item)) for item in settings.EXECUTION_CALLBACK_URLS}
    if parsed.username or parsed.password or parsed.fragment or str(parsed) not in allowed:
        raise ValueError("Callback must match an administrator-configured endpoint")


def authorize_submission(req):
    validate_callback(req.callback_url)
    pools = [pool for pool in list_pool_defs() if pool and pool.get("image_tag") == req.image_tag]
    if len(pools) != 1 or pools[0].get("status") != "active" or pools[0].get("max_containers", 0) <= 0:
        raise ValueError("Execution environment is unavailable")
    return pools[0]
