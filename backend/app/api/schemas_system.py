"""What the System Check and add-on routes answer.

The models describe the answers as they are sent. `extra="allow"` keeps a field that a model
does not name yet, so nothing is ever dropped; the tests fail on such a field.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class Answer(BaseModel):
    """A part of an answer. A field that may be empty is `| None`; none has a default."""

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
