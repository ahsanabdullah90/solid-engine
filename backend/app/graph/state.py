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
    candidates: list[dict[str, Any]]
    classification: dict[str, Any]
    classification_source: str
    proposal_id: str | None
    human_decision: dict[str, Any] | None
    final_status: str
