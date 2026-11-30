from uuid import UUID
from pydantic import BaseModel, Field, HttpUrl, ConfigDict, field_validator, model_validator
from typing import Literal
import json


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

class SourceFile(StrictModel):
    filename: str = Field(min_length=1, max_length=240)
    content: str = Field(max_length=1_048_576)

    @field_validator("filename")
    @classmethod
    def safe_path(cls, value):
        if value == "node_modules" or value.startswith("node_modules/"):
            raise ValueError("node_modules is managed by the execution image")
        if any(ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value or ":" in value:
            raise ValueError("Filename must be a relative POSIX path")
        if any(part in ("", ".", "..") for part in value.split("/")):
            raise ValueError("Filename must remain inside the submission workspace")
        if len(value.encode("utf-8")) > 240:
            raise ValueError("Filename exceeds byte limit")
        return value

    @field_validator("content")
    @classmethod
    def bounded_content(cls, value):
        if len(value.encode("utf-8")) > 1_048_576:
            raise ValueError("File exceeds 1 MiB")
        return value

class ExecutionLimits(StrictModel):
    timeout_seconds: int = Field(default=10, ge=1, le=120, strict=True)
    memory_mb: int = Field(default=256, ge=32, le=512, strict=True)
    pids_limit: int = Field(default=256, ge=1, le=256, strict=True)

class ExecuteRequest(StrictModel):
    idempotency_key: UUID
    image_tag: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/@:-]*$")
    base_ref: str | None = None
    files: list[SourceFile] = Field(min_length=1, max_length=128)
    test_command: str = Field(min_length=1, max_length=8192)
    dependencies: list[str] = Field(default_factory=list, max_length=0)
    limits: ExecutionLimits = Field(default_factory=ExecutionLimits)
    callback_url: HttpUrl | None = None
    metadata: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_submission(self):
        if self.base_ref is not None:
            raise ValueError("base_ref is not supported; submit the complete workspace")
        if "\x00" in self.test_command or not self.test_command.strip():
            raise ValueError("Invalid test command")
        paths = {file.filename for file in self.files}
        if len(paths) != len(self.files):
            raise ValueError("Duplicate submission filenames")
        for path in paths:
            parts = path.split("/")
            if any("/".join(parts[:i]) in paths for i in range(1, len(parts))):
                raise ValueError("A file cannot also be a parent directory")
        if sum(len(file.content.encode("utf-8")) for file in self.files) > 2_097_152:
            raise ValueError("Submission exceeds 2 MiB")
        if len(json.dumps(self.metadata, allow_nan=False).encode("utf-8")) > 16_384:
            raise ValueError("Metadata exceeds 16 KiB")
        if len(json.dumps(self.model_dump(mode="json"), allow_nan=False).encode("utf-8")) > 4_194_304:
            raise ValueError("Encoded submission exceeds 4 MiB")
        return self

class ExecuteResponse(BaseModel):
    job_id: str
    status: Literal["queued"]
    poll_url: str

class JobStatusResponse(BaseModel):
    job_id: str
    status: Literal["queued", "running", "completed", "failed", "timeout"]
    exit_code: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    execution_time_ms: int | None = None
    metadata: dict = {}
    artifacts: dict[str, str] = Field(default_factory=dict)
    artifact_error: str | None = None
    cleanup_verified: bool | None = None
