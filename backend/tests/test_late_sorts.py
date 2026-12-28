"""Sorts that run late or whose queued job was lost.

An approved cloud send is checked again when it runs, and is queued again if its job is lost.
Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.api import routes_proposals
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetStatus,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, Base, create_tables_dev, engine
from app.modules.sorting import nodes
from app.services import api_keys, job_queue, module_state, runtime_settings
from app.services.workload import WATCHER_PAUSE_KEY
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


async def _fresh_database() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await _fresh_database()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Claude, standing in: the number of awaits is the number of sends."""
    review = AsyncMock(return_value=({"confidence": 0.0, "summary": "A picture."}, 1, 1))
    monkeypatch.setattr(nodes, "review_with_claude", review)
    monkeypatch.setitem(api_keys._ENV_KEY_DEFAULTS, "anthropic", "test-key")  # no real key
    monkeypatch.setattr(api_keys, "_read_stored", lambda *_, **__: None)
    monkeypatch.setattr(nodes.sort_cache, "get_cached", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes.sort_cache, "put_cached", AsyncMock())
    return review


class _Queue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def enqueue_job(self, name: str, *args: Any, **options: Any) -> None:
        self.jobs.append((name, args, options))

    async def get(self, key: str) -> None:
        return None

    async def set(self, key: str, value: str, **_: Any) -> bool:
        return True

    async def delete(self, key: str) -> None:
        return None


async def _picture(folder: Path) -> str:
    """One photo with no text in a sorted folder that may use the cloud."""
    folder.mkdir()
    Image.new("RGB", (8, 8), "white").save(folder / "photo.png")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()), local_only=False)
        db.add(root)
        db.add(Project(name="shed", slug="shed"))  # with no name to choose, no send is made
        await db.commit()
        await reconcile_root(db, root)
        asset_id = str(await db.scalar(select(Asset.id)))
    assert (await arq_worker.extract_and_embed_job({}, asset_id))["status"] == "indexed"
    return asset_id


async def _ask_and_approve(asset_id: str, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The first sort asks "send this?"; the owner says Send. The queued job is not run."""
    await arq_worker.classify_asset_job({}, asset_id)
    async with AsyncSessionLocal() as db:
        proposal_id = await db.scalar(
            select(ActionProposal.id).where(
                ActionProposal.action_type == ProposalActionType.CLOUD_SEND
            )
        )
    enqueue = AsyncMock()
    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    async with AsyncSessionLocal() as db:
        await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
        )
    return enqueue


async def _marks(asset_id: str) -> list[str]:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        return list(asset.skipped_steps)


async def _sends() -> list[ProposalStatus]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(
            select(ActionProposal.status)
            .where(ActionProposal.action_type == ProposalActionType.CLOUD_SEND)
            .order_by(ActionProposal.created_at)
        )
        return list(rows.all())


async def test_a_late_approved_send_goes_once_and_is_then_settled(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _picture(tmp_path / "f")
    enqueue = await _ask_and_approve(asset_id, monkeypatch)
    enqueue.assert_awaited_once_with(
        "classify_asset_job", asset_id, job_id=job_queue.owed_sort_id(asset_id)
    )
    assert cloud.await_count == 0 and await _marks(asset_id) == ["cloud-send"]

    await arq_worker.classify_asset_job({}, asset_id)  # days later

    assert cloud.await_count == 1
    assert await _marks(asset_id) == []


async def test_a_lost_send_is_queued_again_by_the_catch_up(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await _ask_and_approve(asset_id, monkeypatch)  # and the job is never run

    queue = _Queue()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})

    once = {"_job_id": job_queue.owed_sort_id(asset_id)}
    assert queue.jobs == [("classify_asset_job", (asset_id,), once)]
    assert await _marks(asset_id) == ["cloud-send"]  # until it has run


async def test_redis_down_at_approval_loses_nothing(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await arq_worker.classify_asset_job({}, asset_id)
    monkeypatch.setattr(job_queue, "enqueue", AsyncMock(side_effect=ConnectionError))
    async with AsyncSessionLocal() as db:
        proposal_id = await db.scalar(
            select(ActionProposal.id).where(
                ActionProposal.action_type == ProposalActionType.CLOUD_SEND
            )
        )
        await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
        )
    assert await _marks(asset_id) == ["cloud-send"]


@pytest.mark.parametrize("change", ["sorting_off", "folder_local", "cap_reached", "file_changed"])
async def test_a_late_send_is_checked_again(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await _ask_and_approve(asset_id, monkeypatch)

    async with AsyncSessionLocal() as db:
        if change == "sorting_off":
            await db.merge(AppSetting(key=module_state.OFF_KEY, value=["sorting"]))
        elif change == "folder_local":
            (await db.scalar(select(WatchedRoot))).local_only = True
        await db.commit()
    if change == "cap_reached":
        monkeypatch.setitem(runtime_settings._ENV_DEFAULTS, "daily_api_spend_cap_usd", 0.0)
    elif change == "file_changed":  # another picture under the same name, not yet read again
        Image.new("RGB", (8, 8), "black").save(tmp_path / "f" / "photo.png")

    await arq_worker.classify_asset_job({}, asset_id)

    assert cloud.await_count == 0
    if change == "file_changed":  # asked again about the new picture
        assert await _sends() == [ProposalStatus.OUT_OF_DATE, ProposalStatus.PROPOSED]


@pytest.mark.parametrize("change", ["folder_read_only", "file_gone"])
async def test_a_late_send_for_a_file_no_longer_sorted_does_nothing(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await _ask_and_approve(asset_id, monkeypatch)
    async with AsyncSessionLocal() as db:
        if change == "folder_read_only":
            (await db.scalar(select(WatchedRoot))).processing_level = "read"
        else:
            (await db.scalar(select(Asset))).status = AssetStatus.MISSING
        await db.commit()

    result = await arq_worker.classify_asset_job({}, asset_id)

    assert result["status"] == "skipped" and cloud.await_count == 0
    assert await _marks(asset_id) == ([] if change == "folder_read_only" else ["cloud-send"])


async def test_a_paused_send_is_left_to_the_catch_up(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await _ask_and_approve(asset_id, monkeypatch)
    async with AsyncSessionLocal() as db:
        db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=[]))
        await db.commit()

    queue = _Queue()
    result = await arq_worker.classify_asset_job({"redis": queue}, asset_id)

    assert result["reason"] == "paused" and queue.jobs == []
    assert cloud.await_count == 0 and await _marks(asset_id) == ["cloud-send"]


@pytest.mark.parametrize("pause", ["nothing", "everything", "gpu_queue"])
async def test_files_waiting_for_a_pause_are_not_called_stuck(tmp_path: Path, pause: str) -> None:
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "a.txt").write_text("Notes.", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()))
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        asset = await db.scalar(select(Asset))
        asset.updated_at = asset.updated_at.replace(year=asset.updated_at.year - 1)
        if pause == "everything":
            db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=[]))
        await db.commit()

    queue = _Queue()
    if pause == "gpu_queue":
        queue.get = AsyncMock(return_value="1")
    result = await arq_worker.stale_asset_sweep_job({"redis": queue})

    assert result["requeued"] == (1 if pause == "nothing" else 0)
