"""Quarantine purge: minimum age, own-folder check, only-copy warnings, and Missing files are logged."""

from __future__ import annotations

import json
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import settings
from app.db.models import AssetStatus, AuditLog
from app.services import quarantine_purge as sa


def _asset(path: Path, days_old: int, status: AssetStatus = AssetStatus.QUARANTINED) -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        status=status,
        full_path=str(path),
        filename=path.name,
        size_bytes=5,
        sha256="abc",
        quarantined_at=datetime.now(UTC) - timedelta(days=days_old),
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


def _offload_record(**kw: Any) -> Any:
    from app.db.models_cloud import CloudSyncState

    base = {
        "state": CloudSyncState.LOCAL_OFFLOADED,
        "remote_name": "gdrive",
        "remote_path": "backup/old.txt",
        "offloaded_quarantine_path": None,
        "remote_size_bytes": 5,
        "remote_sha256": "abc",
        "remote_md5": None,
    }
    base.update(kw)
    return SimpleNamespace(**base)


class _RecordDB:
    def __init__(self, record: Any) -> None:
        self.record = record

    async def scalar(self, stmt: object) -> Any:
        return self.record


def _remote(sha256: str | None = "abc", size: int = 5) -> list[dict[str, Any]]:
    return [
        {"filename": "old.txt", "size_bytes": size, "sha256_checksum": sha256, "md5_checksum": None}
    ]


def _listing(entries: list[dict[str, Any]]) -> Any:
    """rclone's listing of the folder, holding these entries."""
    out = json.dumps(
        [
            {
                "Name": e["filename"],
                "Path": e["filename"],
                "Size": e["size_bytes"],
                "Hashes": {
                    k: v
                    for k, v in (("sha256", e["sha256_checksum"]), ("md5", e["md5_checksum"]))
                    if v
                },
            }
            for e in entries
        ]
    )
    return lambda folder: subprocess.CompletedProcess([], 0, out, "")


async def test_cloud_copy_matching_allows_purge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.services import rclone

    monkeypatch.setattr(rclone, "list_folder", _listing(_remote()))
    asset = _asset(tmp_path / "q.txt", 90)
    ok, why = await sa.cloud_copy_verified(_RecordDB(_offload_record()), asset)  # type: ignore[arg-type]
    assert ok and "matches" in why


@pytest.mark.parametrize(
    ("record", "remote", "expected"),
    [
        (_offload_record(), _remote(sha256="different"), "sha256 differs"),
        (_offload_record(), _remote(size=99), "size differs"),
        (_offload_record(), [], "cloud copy is gone"),
        (_offload_record(remote_sha256=None), _remote(), "no checksum was recorded"),
        (None, _remote(), "no offload record"),
        (
            _offload_record(),
            [
                {
                    "filename": "old.txt",
                    "size_bytes": 5,
                    "sha256_checksum": None,
                    "md5_checksum": "m",
                }
            ],
            "different kinds",
        ),
    ],
)
async def test_cloud_copy_problems_block_purge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    record: Any,
    remote: list[dict[str, Any]],
    expected: str,
) -> None:
    from app.services import rclone

    monkeypatch.setattr(rclone, "list_folder", _listing(remote))
    asset = _asset(tmp_path / "q.txt", 90)
    ok, why = await sa.cloud_copy_verified(_RecordDB(record), asset)  # type: ignore[arg-type]
    assert not ok and expected in why


async def test_cloud_unreachable_blocks_purge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.services import rclone

    def boom(*a: Any) -> list[dict[str, Any]]:
        raise RuntimeError("rclone missing")

    monkeypatch.setattr(rclone, "list_folder", boom)
    asset = _asset(tmp_path / "q.txt", 90)
    ok, why = await sa.cloud_copy_verified(_RecordDB(_offload_record()), asset)  # type: ignore[arg-type]
    assert not ok and "could not be reached" in why


async def test_purge_check_skips_cloud_for_plain_files(tmp_path: Path) -> None:
    asset = _asset(tmp_path / settings.quarantine_dir_name / "2026-01-01" / "plain.txt", 90)
    assert await sa.purge_check(object(), asset, str(tmp_path), datetime.now(UTC)) is None  # type: ignore[arg-type]


async def test_purge_logs_a_missing_file_as_missing_not_purged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forgotten: list[Any] = []

    async def forget(_db: object, gone_asset: Any) -> None:
        forgotten.append(gone_asset)

    monkeypatch.setattr(sa, "forget_content", forget)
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
    assert asset.status == AssetStatus.ARCHIVED and forgotten == [asset]


async def test_a_failed_cleanup_after_a_purge_keeps_the_record_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = _asset(tmp_path / settings.quarantine_dir_name / "2026-01-01" / "gone.txt", 90)
    steps: list[str] = []

    async def fails(*_a: object) -> None:
        raise RuntimeError("no")

    class FakeDB:
        async def get(self, model: object, key: object) -> Any:
            return asset if model is sa.Asset else SimpleNamespace(root_path=str(tmp_path))

        def add(self, obj: object) -> None:
            steps.append("record")

        async def commit(self) -> None:
            steps.append("commit")

        async def rollback(self) -> None:
            steps.append("rollback")

    monkeypatch.setattr(sa, "forget_content", fails)

    result = await sa.purge_quarantined_assets(
        FakeDB(),  # type: ignore[arg-type]
        asset_ids=[asset.id],
        confirm_phrase=sa.PURGE_CONFIRM_PHRASE,
    )

    assert result["missing"] == [str(asset.id)]
    assert steps == ["record", "commit", "rollback"]


async def test_a_warned_file_with_nothing_to_compare_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_bytes(b"words")
    asset = SimpleNamespace(id=uuid.uuid4(), full_path=str(path), sha256=None)

    why = await sa._set_aside_problem(None, asset, path, None, True)  # type: ignore[arg-type]

    assert why == sa.SEEN_CHANGED and path.exists()
