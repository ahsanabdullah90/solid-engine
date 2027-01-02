from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.models import AssetStatus, LinkTargetType, WatchedRoot
from app.modules.rules.feedback_learning import simulate_smart_rules
from app.services.executor import MoveConflictPolicy, SafeExecutor
from app.services.hashing import compute_sha256
from app.watcher.daemon import RootWatchManager
from app.workers.gpu_service import (
    GPU_HEAVY_LOCK_KEY,
    GPU_INTERACTIVE_PENDING_KEY,
    GPU_WORKER_TELEMETRY_KEY,
    DistributedGpuCoordinator,
    LocalGpuManager,
)

# ---------------------------------------------------------------------------
# T1: MoveConflictPolicy & Dry-Run Rule Simulation
# ---------------------------------------------------------------------------


def _make_move_db(asset: SimpleNamespace, root: SimpleNamespace | None = None) -> AsyncMock:
    async def fake_get(model, obj_id):
        if model is WatchedRoot and root and obj_id == root.id:
            return root
        return None

    db = AsyncMock()
    db.get = AsyncMock(side_effect=fake_get)
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    return db


@pytest.mark.asyncio
async def test_move_asset_conflict_skip_leaves_files_untouched(tmp_path: Path) -> None:
    src = tmp_path / "src" / "notes.txt"
    dest = tmp_path / "dest" / "notes.txt"
    src.parent.mkdir(parents=True, exist_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("new version", encoding="utf-8")
    dest.write_text("existing version", encoding="utf-8")

    asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        full_path=str(src),
        filename="notes.txt",
        ext=".txt",
        sha256=compute_sha256(src),
    )
    db = _make_move_db(asset)

    res = await SafeExecutor.move_asset(db, asset, dest, conflict_policy=MoveConflictPolicy.SKIP)
    assert res is None
    assert src.read_text(encoding="utf-8") == "new version"
    assert dest.read_text(encoding="utf-8") == "existing version"
    assert asset.full_path == str(src)
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_move_asset_conflict_rename_new_preserves_existing(tmp_path: Path) -> None:
    src = tmp_path / "src" / "notes.txt"
    dest = tmp_path / "dest" / "notes.txt"
    src.parent.mkdir(parents=True, exist_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("incoming", encoding="utf-8")
    dest.write_text("original", encoding="utf-8")

    asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        full_path=str(src),
        filename="notes.txt",
        ext=".txt",
        sha256=compute_sha256(src),
    )
    db = _make_move_db(asset)

    log = await SafeExecutor.move_asset(
        db, asset, dest, conflict_policy=MoveConflictPolicy.RENAME_NEW
    )
    assert log is not None
    assert dest.read_text(encoding="utf-8") == "original"
    renamed_new = tmp_path / "dest" / "notes_1.txt"
    assert renamed_new.read_text(encoding="utf-8") == "incoming"
    assert asset.full_path == str(renamed_new.resolve())
    assert log.details["conflict_policy"] == "rename_new"


@pytest.mark.asyncio
async def test_move_asset_conflict_rename_existing_and_quarantine_existing(tmp_path: Path) -> None:
    # Case A: rename_existing
    src = tmp_path / "src" / "doc.txt"
    dest = tmp_path / "dest" / "doc.txt"
    src.parent.mkdir(parents=True, exist_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("incoming A", encoding="utf-8")
    dest.write_text("existing A", encoding="utf-8")

    asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        full_path=str(src),
        filename="doc.txt",
        ext=".txt",
        sha256=compute_sha256(src),
    )
    db = _make_move_db(asset)
    log_a = await SafeExecutor.move_asset(
        db, asset, dest, conflict_policy=MoveConflictPolicy.RENAME_EXISTING
    )
    assert log_a is not None
    assert dest.read_text(encoding="utf-8") == "incoming A"
    assert (tmp_path / "dest" / "doc_1.txt").read_text(encoding="utf-8") == "existing A"
    assert log_a.details["displaced_existing"]["action"] == "renamed_existing"

    # Case B: quarantine_existing
    root_dir = tmp_path / "watched"
    root_id = uuid.uuid4()
    src2 = root_dir / "incoming" / "plan.txt"
    dest2 = root_dir / "target" / "plan.txt"
    src2.parent.mkdir(parents=True, exist_ok=True)
    dest2.parent.mkdir(parents=True, exist_ok=True)
    src2.write_text("incoming B", encoding="utf-8")
    dest2.write_text("existing B", encoding="utf-8")

    asset2 = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=root_id,
        full_path=str(src2),
        filename="plan.txt",
        ext=".txt",
        sha256=compute_sha256(src2),
    )
    root_obj = SimpleNamespace(id=root_id, root_path=str(root_dir))
    db2 = _make_move_db(asset2, root=root_obj)

    log_b = await SafeExecutor.move_asset(
        db2, asset2, dest2, conflict_policy=MoveConflictPolicy.QUARANTINE_EXISTING
    )
    assert log_b is not None
    assert dest2.read_text(encoding="utf-8") == "incoming B"
    q_path = Path(log_b.details["displaced_existing"]["quarantine_path"])
    assert q_path.exists()
    assert ".solid_quarantine" in str(q_path)
    assert q_path.read_text(encoding="utf-8") == "existing B"


@pytest.mark.asyncio
async def test_simulate_smart_rules_dry_run_is_readonly_and_detects_conflicts(
    tmp_path: Path,
) -> None:
    move_target = tmp_path / "Invoices"
    move_target.mkdir()
    (move_target / "invoice.pdf").write_bytes(b"existing")

    inbox_file = tmp_path / "Downloads" / "invoice.pdf"
    inbox_file.parent.mkdir()
    inbox_file.write_bytes(b"incoming")

    target_id = uuid.uuid4()
    rule = SimpleNamespace(
        id=uuid.uuid4(),
        name="Invoices PDF",
        priority=100,
        enabled=True,
        path_prefix=None,
        filename_glob="invoice*",
        ext=".pdf",
        keyword_any=[],
        target_type=LinkTargetType.CATEGORY,
        target_id=target_id,
        auto_move_folder=str(move_target),
        hit_count=5,
    )
    asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        full_path=str(inbox_file),
        filename="invoice.pdf",
        ext=".pdf",
        extracted_text_preview="April invoice",
        status=AssetStatus.INBOX,
    )

    db = AsyncMock()
    db.scalars = AsyncMock(
        side_effect=[
            SimpleNamespace(all=lambda: [rule]),
            SimpleNamespace(all=lambda: [asset]),
        ]
    )

    report = await simulate_smart_rules(db, conflict_policy=MoveConflictPolicy.RENAME_NEW)
    assert report["dry_run"] is True
    assert report["matched_count"] == 1
    assert report["matches"][0]["has_conflict"] is True
    assert report["matches"][0]["conflict_resolution"] == "would_rename_new"
    assert report["matches"][0]["resolved_destination"].endswith("invoice_1.pdf")
    # Strict dry-run: no DB mutations, no hit_count bump, no file moved
    assert rule.hit_count == 5
    assert inbox_file.exists()


# ---------------------------------------------------------------------------
# T2 + P1-1: PollingObserver & Hot-Reload RootWatchManager
# ---------------------------------------------------------------------------


class _FakeObserver:
    def __init__(self, timeout: int | None = None) -> None:
        self.timeout = timeout
        self.started = False
        self.stopped = False
        self.joined = False
        self.watches: dict[object, tuple[str, bool]] = {}

    def schedule(self, handler, path: str, recursive: bool = True):
        token = object()
        self.watches[token] = (path, recursive)
        return token

    def unschedule(self, watch) -> None:
        self.watches.pop(watch, None)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float | None = None) -> None:
        self.joined = True


@pytest.mark.asyncio
async def test_root_watch_manager_supports_polling_and_hot_reload(tmp_path: Path) -> None:
    ssd_dir = tmp_path / "SSD"
    usb_dir = tmp_path / "USB"
    ssd_dir.mkdir()
    usb_dir.mkdir()

    native_created: list[_FakeObserver] = []
    polling_created: list[_FakeObserver] = []

    def native_factory():
        obs = _FakeObserver()
        native_created.append(obs)
        return obs

    def polling_factory(timeout: int):
        obs = _FakeObserver(timeout=timeout)
        polling_created.append(obs)
        return obs

    mgr = RootWatchManager(
        loop=asyncio.get_running_loop(),
        pending_events={},
        native_observer_factory=native_factory,
        polling_observer_factory=polling_factory,
    )

    ssd_id = uuid.uuid4()
    usb_id = uuid.uuid4()
    r_ssd = SimpleNamespace(
        id=ssd_id,
        name="SSD",
        root_path=str(ssd_dir),
        ignore_globs=[],
        enabled=True,
        use_polling=False,
        poll_interval_seconds=10,
    )
    r_usb = SimpleNamespace(
        id=usb_id,
        name="USB",
        root_path=str(usb_dir),
        ignore_globs=[],
        enabled=True,
        use_polling=True,
        poll_interval_seconds=15,
    )

    res1 = mgr.sync_roots([r_ssd, r_usb])
    assert res1 == {"added": 2, "removed": 0, "updated": 0, "active": 2}
    assert len(native_created[0].watches) == 1
    assert len(polling_created) == 1 and polling_created[0].timeout == 15
    assert polling_created[0].started

    # Update USB polling interval and remove SSD root
    r_usb_updated = SimpleNamespace(
        id=usb_id,
        name="USB",
        root_path=str(usb_dir),
        ignore_globs=[],
        enabled=True,
        use_polling=True,
        poll_interval_seconds=30,
    )
    res2 = mgr.sync_roots([r_usb_updated])
    assert res2 == {"added": 0, "removed": 1, "updated": 1, "active": 1}
    assert polling_created[0].stopped is True
    assert polling_created[1].timeout == 30
    assert native_created[0].stopped is True

    # A folder that is not there yet is not watched; once it is, it is watched and scanned.
    late = SimpleNamespace(**{**vars(r_usb_updated), "id": uuid.uuid4()})
    late.root_path = str(tmp_path / "late")
    assert mgr.sync_roots([r_usb_updated, late])["added"] == 0 and mgr.take_returned() == []
    (tmp_path / "late").mkdir()
    assert mgr.sync_roots([r_usb_updated, late])["added"] == 1
    assert mgr.take_returned() == [str(late.id)] and mgr.take_returned() == []

    mgr.stop_all()
    assert polling_created[1].stopped and polling_created[2].stopped
    assert native_created[0].stopped is True


def test_a_probe_counts_as_lost_only_once_it_has_answered(monkeypatch) -> None:
    from app.watcher import daemon

    emitter = SimpleNamespace(is_alive=lambda: True)
    observer = SimpleNamespace(emitters=[emitter])
    entry = daemon._ActiveWatchEntry((), False, observer, None, None, probe=1)
    answer = [False]
    monkeypatch.setattr(daemon, "_probe_answers", lambda handle: answer[0])
    assert daemon._still_watching(entry) is True  # never answered: left alone
    answer[0] = True
    assert daemon._still_watching(entry) is True
    answer[0] = False
    assert daemon._still_watching(entry) is False


@pytest.mark.asyncio
async def test_a_watch_that_never_stops_holds_up_nothing(tmp_path: Path, monkeypatch) -> None:
    """A drive pulled out can leave its watch stuck for good."""
    from app.watcher import daemon

    monkeypatch.setattr(daemon, "STOP_SECONDS", 0.2)
    release = threading.Event()

    class _Stuck(_FakeObserver):
        def stop(self) -> None:
            release.wait()

    made: list[_FakeObserver] = []

    def factory():
        made.append(_Stuck() if not made else _FakeObserver())
        return made[-1]

    mgr = RootWatchManager(
        loop=asyncio.get_running_loop(), pending_events={}, native_observer_factory=factory
    )
    (tmp_path / "a").mkdir()
    root = SimpleNamespace(
        id=uuid.uuid4(),
        root_path=str(tmp_path / "a"),
        ignore_globs=[],
        enabled=True,
        use_polling=False,
        poll_interval_seconds=10,
    )
    mgr.sync_roots([root])
    handler = mgr._active[str(root.id)].handler
    (tmp_path / "a").rename(tmp_path / "gone")
    started = time.monotonic()
    assert mgr.sync_roots([root])["removed"] == 1
    (tmp_path / "gone").rename(tmp_path / "a")
    assert mgr.sync_roots([root])["added"] == 1 and made[1].started
    assert handler.given_up and time.monotonic() - started < 2
    mgr.stop_all()
    release.set()


# ---------------------------------------------------------------------------
# T3 + P1-6: Redis GPU Priority Lock, Batching & Shared Worker Telemetry
# ---------------------------------------------------------------------------


class _FakeAsyncRedis:
    def __init__(self, *, broken: bool = False) -> None:
        self.store: dict[str, str] = {}
        self.broken = broken

    async def get(self, key: str):
        if self.broken:
            raise ConnectionError("redis offline")
        return self.store.get(key)

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None):
        if self.broken:
            raise ConnectionError("redis offline")
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def incr(self, key: str) -> int:
        if self.broken:
            raise ConnectionError("redis offline")
        val = int(self.store.get(key, "0")) + 1
        self.store[key] = str(val)
        return val

    async def decr(self, key: str) -> int:
        if self.broken:
            raise ConnectionError("redis offline")
        val = int(self.store.get(key, "0")) - 1
        self.store[key] = str(val)
        return val

    async def expire(self, key: str, seconds: int) -> bool:
        return True

    async def delete(self, key: str) -> int:
        self.store.pop(key, None)
        return 1

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_distributed_gpu_coordinator_locks_and_fallback() -> None:
    redis = _FakeAsyncRedis()
    coord = DistributedGpuCoordinator()

    async with coord.interactive_guard(redis_client=redis):
        assert int(redis.store[GPU_INTERACTIVE_PENDING_KEY]) == 1
    assert GPU_INTERACTIVE_PENDING_KEY not in redis.store

    async with coord.heavy_lock(priority="interactive", redis_client=redis):
        assert GPU_HEAVY_LOCK_KEY in redis.store
    assert GPU_HEAVY_LOCK_KEY not in redis.store

    # Offline Redis gracefully degrades without crashing caller
    broken_redis = _FakeAsyncRedis(broken=True)
    async with coord.interactive_guard(redis_client=broken_redis):
        async with coord.heavy_lock(priority="background", redis_client=broken_redis):
            executed = True
    assert executed is True


@pytest.mark.asyncio
async def test_background_work_waits_while_someone_is_asking() -> None:
    redis = _FakeAsyncRedis()
    coord = DistributedGpuCoordinator()
    took_it = asyncio.Event()

    async def background() -> None:
        async with coord.heavy_lock(priority="background", redis_client=redis):
            took_it.set()

    async with coord.interactive_guard(redis_client=redis):
        waiting = asyncio.create_task(background())
        await asyncio.sleep(0.4)
        assert not took_it.is_set() and GPU_HEAVY_LOCK_KEY not in redis.store
    await asyncio.wait_for(waiting, 5)
    assert took_it.is_set()


@pytest.mark.asyncio
async def test_gpu_telemetry_publish_and_merge() -> None:
    redis = _FakeAsyncRedis()
    mgr = LocalGpuManager()
    mgr._embedder = object()
    mgr._docling = object()

    assert await mgr.publish_gpu_telemetry(redis_client=redis) is True
    payload = json.loads(redis.store[GPU_WORKER_TELEMETRY_KEY])
    assert "docling" in payload["loaded_models"]

    api_mgr = LocalGpuManager()
    merged = await api_mgr.get_merged_gpu_status(redis_client=redis)
    assert merged["worker_telemetry_fresh"] is True
    assert "docling" in merged["loaded_models"]


def _plain_root(folder: Path) -> SimpleNamespace:
    folder.mkdir(exist_ok=True)
    return SimpleNamespace(
        id=uuid.uuid4(),
        root_path=str(folder),
        ignore_globs=[],
        enabled=True,
        use_polling=False,
        poll_interval_seconds=10,
    )


@pytest.mark.asyncio
async def test_a_watch_that_never_works_asks_for_no_scans(tmp_path: Path) -> None:
    made: list[_FakeObserver] = []

    def factory():
        obs = _FakeObserver()
        obs.emitters = [SimpleNamespace(is_alive=lambda: False)]
        made.append(obs)
        return obs

    mgr = RootWatchManager(
        loop=asyncio.get_running_loop(), pending_events={}, native_observer_factory=factory
    )
    root = _plain_root(tmp_path / "share")
    for _ in range(20):
        mgr.sync_roots([root])
        assert mgr.take_returned() == []
    assert len(made) == 2  # set, tried once more at once, then not again for a while

    # One that worked and then stopped is set again, with one scan.
    made[-1].emitters = []
    mgr.sync_roots([root])
    made[-1].emitters = [SimpleNamespace(is_alive=lambda: False)]
    mgr.sync_roots([root])
    assert mgr.take_returned() == [str(root.id)]
    mgr.stop_all()


@pytest.mark.asyncio
async def test_a_folder_that_cannot_be_watched_leaves_the_others_watched(tmp_path: Path) -> None:
    class _Bad(_FakeObserver):
        def schedule(self, handler, path: str, recursive: bool = True):
            if path.endswith("bad"):
                raise OSError("no")
            return super().schedule(handler, path, recursive)

    mgr = RootWatchManager(
        loop=asyncio.get_running_loop(), pending_events={}, native_observer_factory=_Bad
    )
    roots = [_plain_root(tmp_path / name) for name in ("one", "bad", "three")]
    for _ in range(2):
        result = mgr.sync_roots(roots)
    assert result["active"] == 2
    mgr.stop_all()
