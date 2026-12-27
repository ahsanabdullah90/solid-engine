"""With no backup folder chosen, a verified database dump still goes beside the database."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from app.modules.backups import runner as backup_runner
from app.services.local_runtime import data_root


async def test_no_backup_place_still_keeps_a_database_dump(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, int]] = []

    def fake_dump(target_dir: str, *, keep_latest: int) -> dict[str, Any]:
        calls.append((target_dir, keep_latest))
        return {"status": "ok"}

    async def keep(db: object) -> int:
        return 14

    @asynccontextmanager
    async def slot():
        yield

    monkeypatch.setattr(backup_runner, "backup_postgres_db", fake_dump)
    monkeypatch.setattr(backup_runner, "get_keep_db_copies", keep)
    monkeypatch.setattr(backup_runner, "backup_run_slot", slot)
    monkeypatch.setattr(backup_runner, "get_backup_target", _no_target)

    result = await backup_runner.run_full_backup_cycle(object())  # type: ignore[arg-type]

    assert calls == [(str(data_root()), 14)]
    assert result["scope"] == "database_only"
    assert result["same_disk_as_database"] is True
    assert result["dump"] == {"status": "ok"}


async def _no_target(db: object) -> None:
    return None
