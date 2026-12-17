"""Quarantine purge: minimum age, own-folder check, only-copy warnings, and Missing files are logged."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.config import settings
from app.db.models import AssetStatus, AuditLog
from app.services import storage_analytics as sa


def _asset(path: Path, days_old: int, status: AssetStatus = AssetStatus.QUARANTINED) -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        status=status,
        full_path=str(path),
        filename=path.name,
        size_bytes=5,
        sha256="abc",
        updated_at=datetime.now(UTC) - timedelta(days=days_old),
    )


def _quarantine(root: Path, name: str = "old.txt") -> Path:
    folder = root / settings.quarantine_dir_name / "2026-01-01"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"hello")
    return path


def test_young_file_cannot_be_purged(tmp_path: Path) -> None:
    path = _quarantine(tmp_path)
    reason = sa.purge_block_reason(_asset(path, days_old=1), str(tmp_path), datetime.now(UTC))
    assert reason == "too_young"


def test_file_outside_its_own_quarantine_is_refused(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    path = other / settings.quarantine_dir_name / "x.txt"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    reason = sa.purge_block_reason(_asset(path, 90), str(tmp_path / "root"), datetime.now(UTC))
    assert reason == "outside_quarantine_vault"


def test_old_file_in_own_quarantine_may_be_purged(tmp_path: Path) -> None:
    path = _quarantine(tmp_path)
    assert sa.purge_block_reason(_asset(path, 90), str(tmp_path), datetime.now(UTC)) is None


def test_only_copy_warnings(tmp_path: Path) -> None:
    assert sa.only_copy_reason(str(tmp_path / "x" / "vault_originals" / "a.pdf"))
    assert sa.only_copy_reason(str(tmp_path / "x" / "cloud_offload" / "a.pdf"))
    assert sa.only_copy_reason(str(tmp_path / "x" / "plain.pdf")) is None


async def test_purge_logs_a_missing_file_as_missing_not_purged(tmp_path: Path) -> None:
    gone = tmp_path / settings.quarantine_dir_name / "2026-01-01" / "gone.txt"
    asset = _asset(gone, 90)
    root = SimpleNamespace(root_path=str(tmp_path))

    class FakeDB:
        def __init__(self) -> None:
            self.added: list[Any] = []

        async def get(self, model: object, key: object) -> Any:
            return asset if model is sa.Asset else root

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            return None

    db = FakeDB()
    result = await sa.purge_quarantined_assets(
        db,  # type: ignore[arg-type]
        asset_ids=[asset.id],
        confirm_phrase=sa.PURGE_CONFIRM_PHRASE,
    )
    assert result["missing"] == [str(asset.id)] and result["purged"] == []
    logs = [o for o in db.added if isinstance(o, AuditLog)]
    assert [log.action_type for log in logs] == ["PURGE_MISSING"]
    assert asset.status == AssetStatus.ARCHIVED
