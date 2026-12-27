"""What the routes in routes_system.py answer: System Check, add-ons and drives.

The models describe the answers as they are sent. `extra="allow"` keeps a field that a model
does not name yet, so nothing is ever dropped; the tests fail on such a field.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.db.models_system import VolumeKind


class Answer(BaseModel):
    """A part of an answer. A field that may be empty is `| None`.

    Only a field that some answers leave out has a default, and its route does not send it then.
    """

    model_config = ConfigDict(extra="allow")


class Computer(Answer):
    os: str
    cpu_threads: int
    ram_gb: float
    graphics: str | None
    graphics_note: str
    local_ai_on: bool
    nvidia_gpu: bool
    nvidia_vram_gb: float | None
    cuda_ready: bool
    gpu_addon_recommended: bool


class DownloadedModels(Answer):
    folder: str
    size_mb: float


class Found(Answer):
    label: str
    found: bool


class SearchIndex(Answer):
    model: str | None
    ready: int
    total: int


class ModuleReport(Answer):
    key: str
    name: str
    level: Literal["full", "reduced", "off"]
    now: str
    why: str
    improve: list[str]
    addon: str | None


class Recommendation(Answer):
    id: str
    title: str
    detail: str
    addon: str | None
    tab: Literal["system", "gpu", "backups"] | None


class SystemCheckReport(Answer):
    checked_at: str
    computer: Computer
    models: DownloadedModels
    found: list[Found]
    search_index: SearchIndex
    waiting_to_read: int
    waiting_to_transcribe: int
    modules: list[ModuleReport]
    recommendations: list[Recommendation]


class AddonStatus(Answer):
    key: str
    label: str
    ready: bool
    download_mb: int
    downloads: list[str]
    state: Literal["idle", "installing", "done", "failed"]
    step: str
    error: str | None


class Drive(Answer):
    """A local drive or cloud remote, as last seen."""

    id: str
    mount_point: str
    label: str
    kind: VolumeKind
    fs_type: str | None
    total_bytes: int | None
    used_bytes: int | None
    is_online: bool
    last_seen_at: str | None
    paused_root_ids: list[str]
    # The last hash check as it was stored; empty until one has run.
    last_verify: dict[str, Any]


class DriveRoot(Answer):
    """A watched folder on a drive."""

    id: str
    name: str
    root_path: str
    enabled: bool
    local_only: bool
    files: int
    size_bytes: int
    cloud_verified_files: int
    last_reconciled_at: str | None


class DriveDetail(Drive):
    roots: list[DriveRoot]
    # Only a cloud remote has these two.
    cloud_files: int | None = None
    parity: dict[str, int] | None = None


class QueuedCheck(Answer):
    status: Literal["queued", "started_in_api"]
    job_id: str | None


class EjectResult(Answer):
    ejected: bool
    message: str
    paused_roots: list[str]


class ReconnectResult(Answer):
    online: bool
    resumed_roots: list[str]
    message: str
