from pydantic import BaseModel
from typing import Literal, Optional, List

class ImageDefCreate(BaseModel):
    name: str
    runtime: Literal["python", "node"]

class DependencyAdd(BaseModel):
    """Request model for adding a dependency — version is optional (defaults to latest)."""
    name: str
    version: Optional[str] = None

class Dependency(BaseModel):
    """Stored/output model — version is always present after resolution."""
    name: str
    version: str

class TestingConfig(BaseModel):
    enabled: Literal[True] = True
    framework: Literal["pytest", "jest"]
    dependencies: List[Dependency]
    default_test_command: str
    report_format: Literal["pytest-json", "jest-json"]
    report_path: str

class ImageDefOut(BaseModel):
    name: str
    runtime: Literal["python", "node"]
    dependencies: List[Dependency] = []
    status: Literal["draft", "queued", "building", "success", "failed"] | str = "draft"
    image_tag: Optional[str] = None
    build_log: Optional[str] = None
    created_at: str
    updated_at: str
    # testing describes the next build; built_testing is a successful-build snapshot.
    # Null built_testing means an old image has no verified testing metadata.
    testing: Optional[TestingConfig] = None
    built_testing: Optional[TestingConfig] = None
