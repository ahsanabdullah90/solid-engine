""" "Read now" leaves no step out, also for a file a quick reading took just before it."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from test_first_read import _add_folder, _database, _hold, _Redis
from test_rename_recovery import pytestmark as pytestmark

from app.db.models import Asset
from app.db.session import AsyncSessionLocal
from app.services import job_queue
from app.services.workload import load_settings
from app.workers import arq_worker

__all__ = ["_database"]


async def _press_read_now(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from app.api.routes_workload import run_now

    queued: list[str] = []

    async def enqueue(name: str, *args: object, **_: object) -> None:
        queued.append(name)

    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    async with AsyncSessionLocal() as db:
        await run_now(db)
    return queued


async def test_read_now_catches_up_what_a_quick_reading_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _add_folder(tmp_path)
    _hold(monkeypatch, "busy")
    await arq_worker.read_new_files_job({"redis": _Redis()})

    queued = await _press_read_now(monkeypatch)

    assert queued == ["read_new_files_job", "catch_up_skipped_steps_job"]


async def test_a_quick_reading_ends_as_soon_as_read_now_is_pressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _add_folder(tmp_path)

    async def held(ctx: dict) -> str | None:
        async with AsyncSessionLocal() as db:
            return None if (await load_settings(db)).run_now else "busy"

    monkeypatch.setattr(arq_worker, "_heavy_blocked", held)
    monkeypatch.setattr(arq_worker, "FIRST_PAUSE_SECONDS", 0)
    real = arq_worker.extract_and_embed_job

    async def press_after_the_first(ctx: dict, asset_id: str) -> dict:
        result = await real(ctx, asset_id)
        await _press_read_now(monkeypatch)
        return result

    monkeypatch.setattr(arq_worker, "extract_and_embed_job", press_after_the_first)
    redis = _Redis()

    result = await arq_worker.read_new_files_job({"redis": redis})

    assert result["read"] == 1  # the others are read in full, by the round it asks for
    assert redis.jobs.count("read_new_files_job") == 1
    assert redis.jobs.count("catch_up_skipped_steps_job") == 1
    async with AsyncSessionLocal() as db:
        left_out = [a.skipped_steps for a in (await db.scalars(select(Asset))).all()]
    assert sum("sorting" in (steps or []) for steps in left_out) == 1
