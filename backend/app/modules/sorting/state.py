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
    waiting_to_be_read: bool  # changed or new, and not read since
    read_again: bool  # nothing was sent: the file goes back to the reader
    cloud_failed: bool  # a cloud call failed (not refused, not over the limit)
    cloud_limited: bool  # a cloud call was not made: over the daily limit
    cloud_declined: bool  # a cloud model answered that it will not sort this
    claude_tried: bool  # Claude Haiku (first cloud pass) has run for this file
    deepseek_tried: bool  # DeepSeek (backup) has run for this file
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
    move_error: str  # why an approved move did not happen
