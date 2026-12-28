"""What the routes in routes_system.py answer: drives.

The models describe the answers as they are sent. `extra="allow"` keeps a field that a model
does not name yet, so nothing is ever dropped; the tests fail on such a field.
"""

from __future__ import annotations

from typing import Any, Literal

from app.answer import Answer
from app.db.models_system import VolumeKind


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
