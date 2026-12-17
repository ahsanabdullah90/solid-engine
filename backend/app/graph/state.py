from __future__ import annotations

from typing import Any, TypedDict


class FileProcessingState(TypedDict, total=False):
    asset_id: str
    thread_id: str
    root_local_only: bool
    filename: str
    full_path: str
    ext: str
    preview: str
    is_image: bool
    is_sensitive: bool
    needs_consent: bool
    candidates: list[dict[str, Any]]
    classification: dict[str, Any]
    classification_source: str
    sort_method: str  # rule | cache | deepseek | claude | local_ai | guess
    sha256: str | None
    cache_hit: bool
    cached_method: str  # the method that made a cached result
    proposal_id: str | None
    human_decision: dict[str, Any] | None
    final_status: str
