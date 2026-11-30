from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator
import re

class Settings(BaseSettings):
    AUTH_MODE: str = "api_key"
    ENVIRONMENT: str = "development"
    ALLOW_INSECURE_ANONYMOUS: bool = False
    # JSON object mapping stable client IDs to SHA-256 credential digests.
    EXECUTION_API_KEY_HASHES: dict[str, str] = {}
    # Exact destinations controlled by the institution, not student-selected hosts.
    EXECUTION_CALLBACK_URLS: list[str] = []
    REDIS_HOST: str = "localhost"
    SUPPORTED_IMAGES: str = "patchwork-django:latest,patchwork-express:latest"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("EXECUTION_API_KEY_HASHES")
    def validate_credentials(cls, values):
        for client_id, digest in values.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client_id):
                raise ValueError("Invalid execution client ID")
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Execution credentials must be SHA-256 hex digests")
        if len(set(values.values())) != len(values):
            raise ValueError("Execution credentials must be unique per client")
        return values

    @field_validator("AUTH_MODE")
    def validate_auth_mode(cls, v):
        if v not in ["none", "api_key"]:
            raise ValueError(f"Unsupported AUTH_MODE: {v}")
        return v

settings = Settings()
