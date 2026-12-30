"""A folder just added is read at once, documents only, even while the PC is in use."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, update
from test_module_catch_up import _fresh_database
from test_rename_recovery import pytestmark as pytestmark

from app.db.models import Asset, WatchedRoot
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, engine
from app.services.workload import WATCHER_PAUSE_KEY
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker


class _Redis:
    def __init__(self) -> None:
        self.jobs: list[str] = []

    async def get(self, key: str) -> None:
        return None

    async def set(self, key: str, value: str, **_: object) -> None:
        return None

    async def enqueue_job(self, name: str, *args: str, **_: object) -> None:
        self.jobs.append(name)


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await _fresh_database()
    yield
    await engine.dispose()


def _hold(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    async def held(ctx: dict) -> str:
        return reason

    monkeypatch.setattr(arq_worker, "_heavy_blocked", held)
    monkeypatch.setattr(arq_worker, "FIRST_PAUSE_SECONDS", 0)


async def _add_folder(folder: Path, *, added_hours_ago: float = 0) -> None:
    """22 mixed files: 16 documents, 3 videos, 2 pictures, one very large text."""
    for n in range(16):
        (folder / f"note{n}.txt").write_text(f"garden note {n}", encoding="utf-8")
    for n in range(3):
        (folder / f"clip{n}.mp4").write_bytes(b"\0" * (100 + n))
    for n in range(2):
        Image.new("RGB", (20 + n, 20), "white").save(folder / f"photo{n}.png")
    (folder / "huge.txt").write_text("x" * 2000, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()))
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        added = datetime.now(UTC) - timedelta(hours=added_hours_ago)
        await db.execute(update(WatchedRoot).values(created_at=added))
        await db.commit()


async def _by_status() -> dict[str, list[str]]:
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(Asset.filename, Asset.status))).all()
    found: dict[str, list[str]] = {}
    for name, status in rows:
        found.setdefault(status.value, []).append(name)
    return found


@pytest.mark.parametrize("reason", ["in_use", "busy", "night"])
async def test_the_documents_of_a_new_folder_are_read_while_the_pc_is_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    await _add_folder(tmp_path)
    monkeypatch.setattr(arq_worker, "FIRST_FILE_BYTES", 1000)
    _hold(monkeypatch, reason)
    redis = _Redis()

    result = await arq_worker.read_new_files_job({"redis": redis})

    assert result["read"] == 16 and result["waiting"] == 6  # the rest, for the schedule
    found = await _by_status()
    assert sorted(found["NEW"]) == [
        "clip0.mp4", "clip1.mp4", "clip2.mp4", "huge.txt", "photo0.png", "photo1.png",
    ]  # fmt: skip
    assert "classify_asset_job" not in redis.jobs  # sorted later, when the PC is free
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.filename == "note0.txt"))
        assert "sorting" in asset.skipped_steps


@pytest.mark.parametrize("reason", ["battery", "paused", "gpu_queue_paused"])
async def test_battery_and_pause_still_hold_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    await _add_folder(tmp_path)
    _hold(monkeypatch, reason)

    result = await arq_worker.read_new_files_job({"redis": _Redis()})

    assert result["status"] == "waiting" and set(await _by_status()) == {"NEW"}


async def test_pause_stops_the_first_reading_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _add_folder(tmp_path)
    _hold(monkeypatch, "in_use")
    real = arq_worker.extract_and_embed_job

    async def pause_after_the_first(ctx: dict, asset_id: str) -> dict:
        result = await real(ctx, asset_id)
        async with AsyncSessionLocal() as db:
            await db.merge(AppSetting(key=WATCHER_PAUSE_KEY, value=[]))
            await db.commit()
        return result

    monkeypatch.setattr(arq_worker, "extract_and_embed_job", pause_after_the_first)

    result = await arq_worker.read_new_files_job({"redis": _Redis()})

    assert result["read"] == 1


async def test_an_older_folder_and_files_past_the_first_wait_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _add_folder(tmp_path, added_hours_ago=25)
    _hold(monkeypatch, "in_use")
    result = await arq_worker.read_new_files_job({"redis": _Redis()})
    assert result["status"] == "waiting"

    async with AsyncSessionLocal() as db:
        await db.execute(update(WatchedRoot).values(created_at=datetime.now(UTC)))
        await db.commit()
    monkeypatch.setattr(arq_worker, "FIRST_FILES", 5)
    result = await arq_worker.read_new_files_job({"redis": _Redis()})
    assert result["read"] == 5
    assert len((await _by_status())["NEW"]) == 17


async def test_a_scan_of_a_folder_asks_for_the_reading_at_once(tmp_path: Path) -> None:
    await _add_folder(tmp_path)
    async with AsyncSessionLocal() as db:
        root_id = await db.scalar(select(WatchedRoot.id))
    redis = _Redis()

    await arq_worker.reconcile_root_job({"redis": redis}, str(root_id))

    assert "read_new_files_job" in redis.jobs
