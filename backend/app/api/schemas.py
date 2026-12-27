from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.api.schemas_system import Answer
from app.db.models import DuplicateGroupStatus, ProjectStatus
from app.services.cli_audits import AuditMode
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


class WatchedRootCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    root_path: str = Field(..., min_length=1)
    local_only: bool = True
    is_project_container: bool = False
    ignore_globs: list[str] | None = None
    use_polling: bool = False
    poll_interval_seconds: int = Field(default=10, ge=1, le=3600)
    processing_level: FolderLevel = "full"
    folder_levels: dict[str, SubfolderLevel] | None = None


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
    is_project_container: bool
    ignore_globs: list[str]
    enabled: bool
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


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None
    canonical_folder: str | None = None
    keywords: list[str] = Field(default_factory=list)


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    status: ProjectStatus
    description: str | None
    canonical_folder: str | None
    keywords: list[str]
    created_at: datetime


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
class IgnoredGroup(Answer):
    group_id: str
    status: DuplicateGroupStatus


class ResolvedGroup(Answer):
    group_id: str
    kept_asset_id: str
    quarantined: list[str]


class GroupComparison(Answer):
    group_id: str
    method: Literal["saved", "claude", "local_ai", "plain"]
    private: bool
    # The summary, the suggested copy and why, as stored with the group.
    analysis: dict[str, Any]
    # Only a saved summary has it: how it was first made.
    original_method: str | None = None


class CliTools(Answer):
    czkawka_cli: bool


class CliAuditReport(Answer):
    status: Literal["ok", "unavailable", "skipped", "failed"]
    available: bool
    mode: AuditMode
    count: int
    findings: list[dict[str, Any]]
    # Only when nothing was audited or the program failed.
    reason: str | None = None


class TextDiff(Answer):
    left_label: str
    right_label: str
    added_lines: int
    removed_lines: int
    lines: list[str]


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
