from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
)

from app.api.schemas_system import Answer
from app.db.models import ProjectStatus
from app.services.workload import is_system_path

# How much work a folder gets (services/workload.py). A watched folder itself cannot be skipped.
FolderLevel = Literal["list", "read", "full"]
SubfolderLevel = Literal["skip", "list", "read", "full"]


class ValidationProblem(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class Refusal(BaseModel):
    """What a 422 answer holds: a sentence, or the list of fields that did not pass."""

    detail: str | list[ValidationProblem]


class HealthResponse(BaseModel):
    status: str
    database: str
    pgvector: str
    redis: str
    computer: str  # which computer this is (MACHINE_NAME, else its own name)


class WatchedRootCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    root_path: str = Field(..., min_length=1)
    local_only: bool = True
    is_intake: bool = False
    confirm_synced: bool = False  # said yes to an intake folder that a cloud drive uploads
    is_project_container: bool = False
    ignore_globs: list[str] | None = None
    use_polling: bool = False
    poll_interval_seconds: int = Field(default=10, ge=1, le=3600)
    processing_level: FolderLevel = "full"
    folder_levels: dict[str, SubfolderLevel] | None = None

    @field_validator("root_path")
    @classmethod
    def unquoted(cls, value: str) -> str:
        """Windows "Copy as path" puts quotation marks around the path."""
        cleaned = value.strip().strip('"').strip()
        if not cleaned:
            raise ValueError("Give the folder's path.")
        return cleaned


class ChosenFolder(BaseModel):
    """What the folder window answered: None when it was closed without a choice."""

    path: str | None


class FolderCounts(BaseModel):
    found: int
    read: int
    waiting: int


class WatchedRootUpdate(BaseModel):
    enabled: bool | None = None
    local_only: bool | None = None
    is_project_container: bool | None = None
    ignore_globs: list[str] | None = None
    use_polling: bool | None = None
    poll_interval_seconds: int | None = Field(default=None, ge=1, le=3600)
    processing_level: FolderLevel | None = None
    folder_levels: dict[str, SubfolderLevel] | None = Field(default=None, max_length=200)


class WatchedRootRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    root_path: str
    local_only: bool
    is_intake: bool = False
    is_project_container: bool
    ignore_globs: list[str]
    enabled: bool
    paused_as_away: bool = False
    use_polling: bool
    poll_interval_seconds: int
    processing_level: str
    folder_levels: dict[str, str]
    last_reconciled_at: datetime | None
    created_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def system_folder(self) -> bool:
        """System and program folders are always listed only, whatever their level says."""
        return is_system_path(self.root_path)


class ProjectNaming(BaseModel):
    """How files filed in a project would be named. Empty means they keep their name and place."""

    folder_template: str | None = Field(default=None, max_length=200)
    name_template: str | None = Field(default=None, max_length=200)

    @field_validator("folder_template", "name_template")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class NamingExampleRequest(ProjectNaming):
    project_name: str = Field(default="", max_length=200)


class NamingExample(Answer):
    """What a made-up invoice, `before`, would be called in this project."""

    before: str
    folder: str  # inside the project's folder, "" for none
    filename: str
    keeps_old_name: bool


class ProjectCreate(ProjectNaming):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(None, max_length=2000)
    canonical_folder: str | None = Field(None, max_length=1000)
    keywords: list[Annotated[str, Field(max_length=100)]] = Field(
        default_factory=list, max_length=50
    )


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    status: ProjectStatus
    description: str | None
    canonical_folder: str | None
    folder_template: str | None
    name_template: str | None
    keywords: list[str]
    created_at: datetime
    # Why a folder saved earlier is not used for moves, in words. Filled by the list only.
    folder_problem: str | None = None


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    parent_id: uuid.UUID | None = None
    description: str | None = None
    is_sensitive: bool = False


class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str
    description: str | None
    is_sensitive: bool


# ---------------------------------------------------------------- the Duplicates screen


# ---------------------------------------------------------------- the Quarantine screen
class QuarantineItem(Answer):
    asset_id: str
    filename: str
    quarantine_path: str
    size_bytes: int
    age_days: int
    is_expired: bool
    quarantined_at: str | None  # empty only when no date was recorded


class QuarantineQueue(Answer):
    retention_days: int
    total_items: int
    total_bytes: int
    expired_bytes: int
    items: list[QuarantineItem]


class PurgePreviewItem(Answer):
    asset_id: str
    # Why it would be left out, or None. A file the database does not know has no other field.
    blocked: str | None
    filename: str | None = None
    size_bytes: int | None = None
    only_copy_warning: str | None = None
    seen: str | None = None  # sent back with the purge


class PurgePreview(Answer):
    items: list[PurgePreviewItem]
    purgeable_count: int
    purgeable_bytes: int
    only_copy_count: int


class PurgeLeft(Answer):
    asset_id: str
    reason: str


class PurgeResult(Answer):
    purged: list[str]
    missing: list[str]
    skipped: list[PurgeLeft]
    freed_bytes: int
