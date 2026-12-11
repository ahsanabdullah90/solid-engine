from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import ProjectStatus


class HealthResponse(BaseModel):
    status: str
    database: str
    pgvector: str
    redis: str


class WatchedRootCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    root_path: str = Field(..., min_length=1)
    local_only: bool = False
    is_project_container: bool = False
    ignore_globs: list[str] | None = None
    use_polling: bool = False
    poll_interval_seconds: int = Field(default=10, ge=1, le=3600)


class WatchedRootUpdate(BaseModel):
    enabled: bool | None = None
    local_only: bool | None = None
    is_project_container: bool | None = None
    ignore_globs: list[str] | None = None
    use_polling: bool | None = None
    poll_interval_seconds: int | None = Field(default=None, ge=1, le=3600)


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
    last_reconciled_at: datetime | None
    created_at: datetime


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
