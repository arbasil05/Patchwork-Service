import hashlib
import hmac
from fastapi import Header, HTTPException
from config.settings import settings

def verify_client(x_api_key: str | None = Header(None, alias="X-API-Key")):
    if settings.AUTH_MODE == "none":
        if settings.ENVIRONMENT.lower() != "development" or not settings.ALLOW_INSECURE_ANONYMOUS:
            raise HTTPException(503, "Anonymous execution is disabled")
        return {"client_id": "anonymous"}
    if settings.AUTH_MODE != "api_key" or not settings.EXECUTION_API_KEY_HASHES:
        raise HTTPException(503, "Execution authentication is not configured")
    if not isinstance(x_api_key, str) or not 32 <= len(x_api_key) <= 256:
        raise HTTPException(401, "Invalid API key")
    digest = hashlib.sha256(x_api_key.encode("utf-8")).hexdigest()
    client_id = None
    for candidate, expected in settings.EXECUTION_API_KEY_HASHES.items():
        if hmac.compare_digest(digest, expected):
            client_id = candidate
    if client_id is None:
        raise HTTPException(401, "Invalid API key")
    return {"client_id": client_id}
