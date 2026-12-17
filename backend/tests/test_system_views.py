"""Unit tests for the Drives, AI & GPU, Backups and runtime-settings services (no DB needed)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db.models_system import BackupCadence
from app.services.backup_schedules import is_due, latest_slot, next_slot
from app.services.ingestion import DropError, sanitize_drop_filename, save_dropped_file
from app.services.runtime_settings import RuntimeSettingError, validate_runtime_value
from app.services.storage_volumes import (
    IS_WINDOWS,
    classify_hash_check,
    detect_local_volumes,
    volume_for_path,
)
from app.workers import arq_worker


def test_runtime_values_are_bounded_and_typed() -> None:
    assert validate_runtime_value("daily_api_spend_cap_usd", 5) == 5.0
    assert validate_runtime_value("gpu_idle_unload_seconds", 90) == 90
    assert validate_runtime_value("enable_local_gpu", False) is False
    assert validate_runtime_value("enable_local_gpu", True) is True
    assert validate_runtime_value("private_categories_stay_local", False) is False
    for key, bad in [
        ("private_categories_stay_local", "yes"),
        ("private_categories_stay_local", 0),
        ("daily_api_spend_cap_usd", -1),
        ("daily_api_spend_cap_usd", 51),
        ("gpu_idle_unload_seconds", 10),
        ("gpu_idle_unload_seconds", 90.5),
        ("gpu_idle_unload_seconds", True),
        ("enable_local_gpu", 1),
        ("enable_local_gpu", "true"),
        ("unknown_setting", 1),
    ]:
        with pytest.raises(RuntimeSettingError):
            validate_runtime_value(key, bad)


def test_schedule_slots_daily_weekly_hourly() -> None:
    now = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)  # a Friday
    assert latest_slot(now, BackupCadence.DAILY, 4, 0, 0) == datetime(
        2026, 12, 10, 4, 0, tzinfo=UTC
    )
    assert next_slot(now, BackupCadence.DAILY, 4, 0, 0) == datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
    assert latest_slot(now, BackupCadence.WEEKLY, 5, 0, 6) == datetime(
        2026, 12, 6, 5, 0, tzinfo=UTC
    )
    assert latest_slot(now, BackupCadence.HOURLY, 0, 30, 0) == datetime(
        2026, 12, 11, 2, 30, tzinfo=UTC
    )


def test_schedule_due_logic_runs_missed_slot_once() -> None:
    now = datetime(2026, 12, 11, 4, 10, tzinfo=UTC)
    sched = SimpleNamespace(
        enabled=True,
        cadence=BackupCadence.DAILY,
        hour=4,
        minute=0,
        weekday=0,
        created_at=now - timedelta(days=3),
        last_run_at=now - timedelta(days=1),
    )
    assert is_due(sched, now)
    sched.last_run_at = now - timedelta(minutes=5)
    assert not is_due(sched, now)
    sched.enabled = False
    sched.last_run_at = None
    assert not is_due(sched, now)
    # A schedule created after today's slot waits for tomorrow instead of firing right away.
    fresh = SimpleNamespace(
        enabled=True,
        cadence=BackupCadence.DAILY,
        hour=4,
        minute=0,
        weekday=0,
        created_at=now - timedelta(minutes=1),
        last_run_at=None,
    )
    assert not is_due(fresh, now)


def test_volume_for_path_picks_longest_mount() -> None:
    if IS_WINDOWS:
        mounts = ["C:\\", "D:\\"]
        assert volume_for_path("d:\\Work\\file.txt", mounts) == "D:\\"
        assert volume_for_path("E:\\x", mounts) is None
    else:
        mounts = ["/", "/mnt/data"]
        assert volume_for_path("/mnt/data/a.txt", mounts) == "/mnt/data"
        assert volume_for_path("/mnt/database/a.txt", mounts) == "/"


def test_detect_local_volumes_finds_this_machine(tmp_path: Path) -> None:
    vols = detect_local_volumes([str(tmp_path)])
    assert vols
    assert all(v.total_bytes and v.total_bytes > 0 for v in vols)


def test_classify_hash_check_separates_edits_from_corruption() -> None:
    indexed = datetime(2026, 12, 1, tzinfo=UTC)
    asset = SimpleNamespace(sha256="a" * 64, file_modified_at=indexed)
    assert classify_hash_check(asset, "a" * 64, indexed) == "ok"
    assert classify_hash_check(asset, "b" * 64, indexed + timedelta(hours=1)) == "changed"
    assert classify_hash_check(asset, "b" * 64, indexed) == "corrupt"
    assert classify_hash_check(asset, None, None) == "missing"


def test_sanitize_drop_filename_strips_paths_and_reserved_names() -> None:
    assert sanitize_drop_filename("../../etc/passwd") == "passwd"
    assert sanitize_drop_filename("C:\\Users\\x\\report?.pdf") == "report.pdf"
    for bad in ["", "..", "CON.txt", "   "]:
        with pytest.raises(DropError):
            sanitize_drop_filename(bad)


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def test_save_dropped_file_never_overwrites(tmp_path: Path) -> None:
    existing = tmp_path / "notes.txt"
    existing.write_text("original", encoding="utf-8")
    root = SimpleNamespace(enabled=True, root_path=str(tmp_path))

    saved = await save_dropped_file(root, "notes.txt", _chunks(b"new upload"))
    assert saved.name == "notes_1.txt"
    assert existing.read_text(encoding="utf-8") == "original"
    assert saved.read_bytes() == b"new upload"
    assert not list(tmp_path.glob("*.solid_tmp"))

    root.enabled = False
    with pytest.raises(DropError):
        await save_dropped_file(root, "x.txt", _chunks(b"x"))


class _FakeRedis:
    def __init__(self, paused: bool) -> None:
        self.paused = paused
        self.enqueued: list[tuple] = []

    async def get(self, key: str) -> bytes | None:
        return b"1" if self.paused else None

    async def enqueue_job(self, *args, **kwargs) -> None:
        self.enqueued.append((args, kwargs))


async def test_extract_job_defers_while_gpu_queue_paused() -> None:
    redis = _FakeRedis(paused=True)
    result = await arq_worker.extract_and_embed_job(
        {"redis": redis}, "00000000-0000-0000-0000-000000000000"
    )
    assert result["status"] == "deferred"
    assert redis.enqueued == [
        (("extract_and_embed_job", "00000000-0000-0000-0000-000000000000"), {"_defer_by": 60})
    ]

    assert await arq_worker._heavy_blocked({"redis": redis}) == "gpu_queue_paused"


def test_drop_temp_suffix_is_ignored_by_watcher() -> None:
    from app.config import settings

    assert "*.solid_tmp" in settings.default_ignore_globs


def test_local_gpu_manager_reports_actual_whisper_size() -> None:
    from app.workers.gpu_service import LocalGpuManager, RTX3070TiManager

    assert RTX3070TiManager is LocalGpuManager
    manager = LocalGpuManager()
    manager._whisper = object()
    manager._whisper_size = "small"
    assert manager.get_gpu_status()["loaded_models"] == ["faster-whisper:small"]
    manager._whisper_size = "base"
    assert manager.get_gpu_status()["loaded_models"] == ["faster-whisper:base"]


async def test_gpu_jobs_follow_active_local_ai_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    import httpx

    from app.services import gpu_jobs, local_ai

    async def fake_current_model() -> str:
        return "qwen2.5:3b"

    @asynccontextmanager
    async def fake_heavy_lock(**_: object):
        yield

    calls: list[tuple[str, str, object]] = []
    loaded = False

    class FakeAsyncClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, url: str) -> httpx.Response:
            calls.append(("GET", url, None))
            models = [{"name": "qwen2.5:3b:latest", "size_vram": 0}] if loaded else []
            return httpx.Response(200, json={"models": models}, request=httpx.Request("GET", url))

        async def post(self, url: str, json: dict | None = None) -> httpx.Response:
            nonlocal loaded
            calls.append(("POST", url, json))
            loaded = (json or {}).get("keep_alive") != 0
            return httpx.Response(200, json={}, request=httpx.Request("POST", url))

    # This test covers the "local AI switched on" path; CI runs with ENABLE_LOCAL_GPU=false.
    monkeypatch.setattr(gpu_jobs.settings, "enable_local_gpu", True)
    monkeypatch.setattr(local_ai, "current_model", fake_current_model)
    monkeypatch.setattr(gpu_jobs.gpu_manager.coordinator, "heavy_lock", fake_heavy_lock)
    monkeypatch.setattr(gpu_jobs.httpx, "AsyncClient", FakeAsyncClient)

    initial = await gpu_jobs.get_vlm_status()
    assert initial["model"] == "qwen2.5:3b"
    assert initial["loaded"] is False

    after_load = await gpu_jobs.load_vlm()
    assert after_load["model"] == "qwen2.5:3b"
    assert after_load["loaded"] is True

    after_evict = await gpu_jobs.evict_vlm()
    assert after_evict["model"] == "qwen2.5:3b"
    assert after_evict["loaded"] is False

    post_payloads = [payload for method, _, payload in calls if method == "POST"]
    assert post_payloads[0]["model"] == "qwen2.5:3b"
    assert post_payloads[1] == {"model": "qwen2.5:3b", "keep_alive": 0}
