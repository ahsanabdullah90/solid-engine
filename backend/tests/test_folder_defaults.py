"""New watched folders start local-only (no cloud until the owner switches it off)."""

from __future__ import annotations

from app.api.schemas import WatchedRootCreate
from app.db.models import WatchedRoot


def test_new_folder_is_local_only_by_default() -> None:
    assert WatchedRootCreate(name="Docs", root_path="/tmp/docs").local_only is True
    assert WatchedRoot.__table__.c.local_only.default.arg is True
