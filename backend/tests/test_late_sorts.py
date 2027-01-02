"""Sorts that run late or whose queued job was lost, and which pictures the cloud is given.

An approved cloud send is checked again when it runs, and is queued again if its job is lost.
A picture is sent only as the bytes that were read and checked, or approved.
Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fresh_database import empty_tables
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
from app.db.session import AsyncSessionLocal, engine
from app.modules.expiry_dates import tracker
from app.modules.sorting import nodes
from app.modules.sorting.workflow import run_file_workflow
from app.services import (
    api_keys,
    cloud_door,
    job_queue,
    llm_clients,
    module_state,
    read_result,
    runtime_settings,
    workload,
)
from app.services.workload import WATCHER_PAUSE_KEY
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


async def _fresh_database() -> None:
    await empty_tables()


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await _fresh_database()
    yield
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
        # The door holds the limit, so the real call runs and the library is the stand-in.
        monkeypatch.setattr(nodes, "review_with_claude", llm_clients.review_with_claude)
        library = SimpleNamespace(messages=SimpleNamespace(create=cloud))
        monkeypatch.setattr(cloud_door, "AsyncAnthropic", lambda **_: library)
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
        asset.status = AssetStatus.INDEXED  # read, and its sort lost
        if pause == "everything":
            db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=[]))
        await db.commit()

    queue = _Queue()
    if pause == "gpu_queue":
        queue.get = AsyncMock(return_value="1")
    result = await arq_worker.stale_asset_sweep_job({"redis": queue})

    assert result["requeued"] == (1 if pause == "nothing" else 0)


READABLE = "Home insurance policy for the garden shed and its roof. Valid until 2027-03-01."


async def _readable_picture(folder: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A picture whose text the reader can give, so it needs no approval to be sent."""
    outcome = SimpleNamespace(source="tesseract", text=READABLE, pages=(), private=False)
    monkeypatch.setattr(arq_worker, "read_scanned", AsyncMock(return_value=outcome))
    monkeypatch.setattr(arq_worker, "_detect_expiry_safely", AsyncMock())
    return await _picture(folder)


async def _asset() -> Asset:
    async with AsyncSessionLocal() as db:
        return await db.scalar(select(Asset))


def _replace(folder: Path) -> None:
    Image.new("RGB", (8, 8), "black").save(folder / "photo.png")


async def test_the_picture_that_was_read_is_the_one_sent(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _readable_picture(tmp_path / "f", monkeypatch)
    read = (tmp_path / "f" / "photo.png").read_bytes()
    assert (await _asset()).text_sha256 == hashlib.sha256(read).hexdigest()

    await arq_worker.classify_asset_job({}, asset_id)

    assert cloud.await_args.kwargs["image"] == read
    assert cloud.await_args.kwargs["answer"].picture_checked


@pytest.mark.parametrize("case", ["replaced", "no_recorded_reading"])
async def test_an_unread_picture_is_not_sent_and_is_read_again(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    asset_id = await _readable_picture(tmp_path / "f", monkeypatch)
    if case == "replaced":  # before any scan has noticed
        _replace(tmp_path / "f")
    else:  # read by an earlier version of the app
        async with AsyncSessionLocal() as db:
            (await db.scalar(select(Asset))).text_sha256 = None
            await db.commit()

    await arq_worker.classify_asset_job({}, asset_id)

    assert cloud.await_count == 0
    assert (await _asset()).status == AssetStatus.NEW
    queue = _Queue()
    assert (await arq_worker.extract_and_embed_job({"redis": queue}, asset_id))["status"] == (
        "indexed"
    )
    await arq_worker.classify_asset_job({}, asset_id)
    now = (tmp_path / "f" / "photo.png").read_bytes()
    assert cloud.await_count == 1 and cloud.await_args.kwargs["image"] == now


async def test_an_approved_picture_is_sent_as_approved(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await _ask_and_approve(asset_id, monkeypatch)

    await arq_worker.classify_asset_job({}, asset_id)

    assert cloud.await_args.kwargs["image"] == (tmp_path / "f" / "photo.png").read_bytes()


async def _document(folder: Path) -> str:
    folder.mkdir()
    (folder / "shed.txt").write_text(READABLE, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()), local_only=False)
        db.add(root)
        db.add(Project(name="shed", slug="shed"))  # with no name to choose, no send is made
        await db.commit()
        await reconcile_root(db, root)
        asset_id = str(await db.scalar(select(Asset.id)))
    assert (await arq_worker.extract_and_embed_job({}, asset_id))["status"] == "indexed"
    return asset_id


@pytest.mark.parametrize("kind", ["picture", "document"])
async def test_a_changed_file_waiting_to_be_read_is_not_sent(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    deepseek = AsyncMock()
    monkeypatch.setattr(nodes, "classify_with_deepseek", deepseek)
    monkeypatch.setitem(api_keys._ENV_KEY_DEFAULTS, "deepseek", "test-key")
    if kind == "picture":
        asset_id = await _readable_picture(tmp_path / "f", monkeypatch)
        Image.new("RGB", (16, 16), "black").save(tmp_path / "f" / "photo.png")
    else:
        asset_id = await _document(tmp_path / "f")
        (tmp_path / "f" / "shed.txt").write_text(READABLE + " Renewed.", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.scalar(select(WatchedRoot)))
    after_scan = await _asset()
    # The scan marks the file for reading; the old text stays until it is read.
    assert after_scan.status == AssetStatus.NEW and after_scan.sha256 is None
    assert after_scan.extracted_text_preview == READABLE

    result = await arq_worker.classify_asset_job({}, asset_id)

    assert result["reason"] == "not_read_yet"
    await run_file_workflow(asset_id)  # "sort now" on the screen does not go through the queue
    assert cloud.await_count == 0 and deepseek.await_count == 0


async def test_a_folder_set_to_read_only_is_not_sorted_late(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _readable_picture(tmp_path / "f", monkeypatch)
    async with AsyncSessionLocal() as db:
        (await db.scalar(select(WatchedRoot))).processing_level = "read"
        proposal = ActionProposal(
            asset_id=uuid.UUID(asset_id),
            action_type=ProposalActionType.LINK,
            status=ProposalStatus.EXPIRED,
            payload={},
        )
        db.add(proposal)
        await db.commit()

    result = await arq_worker.classify_asset_job({}, asset_id)

    assert result["reason"] == "folder_not_sorted" and cloud.await_count == 0
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as refused:  # "Sort again" says so
            await routes_proposals.sort_again(proposal.id, db)
    assert refused.value.status_code == 409


@pytest.fixture
def claude_dates(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    answer = AsyncMock(return_value=({}, 1, 1))
    monkeypatch.setattr(tracker, "extract_expiry_with_claude", answer)
    monkeypatch.setattr(tracker, "local_ai_ready", AsyncMock(return_value=False))
    monkeypatch.setattr(tracker, "_cache_get", AsyncMock(return_value=None))
    monkeypatch.setattr(tracker, "_cache_put", AsyncMock())
    monkeypatch.setitem(api_keys._ENV_KEY_DEFAULTS, "anthropic", "test-key")  # no real key
    monkeypatch.setattr(api_keys, "_read_stored", lambda *_, **__: None)
    return answer


@pytest.mark.parametrize("case", ["as_read", "replaced", "no_recorded_reading", "waiting"])
async def test_expiry_dates_sends_only_the_picture_that_was_read(
    tmp_path: Path, claude_dates: AsyncMock, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    await _readable_picture(tmp_path / "f", monkeypatch)
    read = (tmp_path / "f" / "photo.png").read_bytes()
    if case == "replaced":
        _replace(tmp_path / "f")
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset))
        if case == "no_recorded_reading":
            asset.text_sha256 = None
        if case == "waiting":
            asset.status = AssetStatus.NEW
        await db.commit()
        await tracker.detect_expiry_for_asset(db, asset, background=False)

    if case == "as_read":
        assert claude_dates.await_args.kwargs["image"] == read
        assert claude_dates.await_args.kwargs["answer"].picture_checked
        return
    assert claude_dates.await_count == 0
    expected = AssetStatus.NEW if case in ("replaced", "waiting") else AssetStatus.INDEXED
    assert (await _asset()).status == expected


async def test_a_picture_is_judged_on_all_of_its_text(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_text = "Garden notes. " * 500 + "Passport number on the last line."
    outcome = SimpleNamespace(source="tesseract", text=long_text, pages=(), private=False)
    monkeypatch.setattr(arq_worker, "read_scanned", AsyncMock(return_value=outcome))
    monkeypatch.setattr(arq_worker, "_detect_expiry_safely", AsyncMock())
    asset_id = await _picture(tmp_path / "f")
    assert "Passport" not in (await _asset()).extracted_text_preview

    await arq_worker.classify_asset_job({}, asset_id)

    assert cloud.await_count == 0


@pytest.mark.parametrize("step", ["sorting", "expiry"])
async def test_a_picture_with_more_text_than_is_stored_stays_here(
    tmp_path: Path,
    cloud: AsyncMock,
    claude_dates: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    text = READABLE + " Garden notes." * 3000  # more than the stored pieces can hold
    outcome = SimpleNamespace(source="tesseract", text=text, pages=(), private=False)
    monkeypatch.setattr(arq_worker, "read_scanned", AsyncMock(return_value=outcome))
    monkeypatch.setattr(arq_worker, "_detect_expiry_safely", AsyncMock())
    asset_id = await _picture(tmp_path / "f")

    if step == "sorting":
        await arq_worker.classify_asset_job({}, asset_id)
    else:
        async with AsyncSessionLocal() as db:
            await tracker.detect_expiry_for_asset(
                db, await db.get(Asset, uuid.UUID(asset_id)), background=False
            )

    assert cloud.await_count == 0 and claude_dates.await_count == 0


async def test_the_reading_job_also_reads_the_whole_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = AsyncMock(return_value=None)
    monkeypatch.setattr(read_result, "read_and_keep", read)
    asset_id = await _picture(tmp_path / "whole")
    assert str(read.await_args.args[0].id) == asset_id


async def test_a_yes_for_a_picture_changed_since_says_so_and_asks_again(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _picture(tmp_path / "f")
    await arq_worker.classify_asset_job({}, asset_id)
    monkeypatch.setattr(job_queue, "enqueue", AsyncMock())
    Image.new("RGB", (9, 9), "black").save(tmp_path / "f" / "photo.png")
    async with AsyncSessionLocal() as db:
        proposal_id = await db.scalar(select(ActionProposal.id))
        answer = await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
        )
    assert answer["result"] == "OUT_OF_DATE"

    await arq_worker.classify_asset_job({}, asset_id)  # the queued sort
    assert cloud.await_count == 0
    assert await _sends() == [ProposalStatus.OUT_OF_DATE, ProposalStatus.PROPOSED]


class _Keeping(_Queue):
    def __init__(self) -> None:
        super().__init__()
        self.kept: dict[str, str] = {}

    async def zrange(self, *_: Any, **__: Any) -> list[bytes]:
        return []  # no queued job is left: each was run by hand

    default_queue_name = "test"

    async def get(self, key: str) -> str | None:
        return self.kept.get(key)

    async def set(self, key: str, value: str, **_: Any) -> bool:
        self.kept[key] = value
        return True


async def test_files_sorted_while_the_cloud_was_down_are_sorted_again(
    tmp_path: Path, cloud: AsyncMock
) -> None:
    folder = tmp_path / "f"
    folder.mkdir()
    for number in range(3):
        (folder / f"note{number}.txt").write_text(f"Roof plan number {number}.", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()), local_only=False)
        db.add(root)
        db.add(Project(name="shed", slug="shed"))
        await db.commit()
        await reconcile_root(db, root)
        ids = [str(i) for i in await db.scalars(select(Asset.id))]
    cloud.side_effect = RuntimeError("no connection")
    for asset_id in ids:
        await arq_worker.extract_and_embed_job({}, asset_id)
        await arq_worker.classify_asset_job({}, asset_id)
    assert [await _marks(i) for i in ids] == [["cloud-again"]] * 3

    queue = _Keeping()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})  # no answer yet: waits
    assert len(queue.jobs) == 1
    tried = queue.jobs[0][1][0]

    cloud.side_effect = None
    await arq_worker.classify_asset_job({}, tried)
    assert await _marks(tried) == []
    async with AsyncSessionLocal() as db:
        assert (await workload.workload_status(db, None, 1))["state"] == "working"

    await arq_worker.catch_up_skipped_steps_job({"redis": queue})  # it answers: the rest
    assert sorted(job[1][0] for job in queue.jobs[1:]) == sorted(set(ids) - {tried})


@pytest.mark.parametrize("how", ["fails", "declines", "limit"])
async def test_one_bad_file_does_not_hold_up_the_others(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    folder = tmp_path / "f"
    folder.mkdir()
    for number in range(3):
        (folder / f"note{number}.txt").write_text(f"Roof plan number {number}.", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()), local_only=False)
        db.add(root)
        db.add(Project(name="shed", slug="shed"))
        await db.commit()
        await reconcile_root(db, root)
        ids = [str(i) for i in await db.scalars(select(Asset.id).order_by(Asset.filename))]
    cloud.side_effect = RuntimeError("no connection")
    for asset_id in ids:
        await arq_worker.extract_and_embed_job({}, asset_id)
        await arq_worker.classify_asset_job({}, asset_id)

    async def review(**asked: Any) -> tuple[Any, int, int]:
        if asked["filename"] == "note0.txt":
            if how == "fails":
                raise RuntimeError("bad request")
            if how == "limit":
                raise cloud_door.OverDailyLimit("reached")
            return None, 1, 1
        return {"confidence": 0.0, "summary": "ok"}, 1, 1

    cloud.side_effect = review
    queue = _Keeping()
    now = [1_000_000_000.0]
    monkeypatch.setattr(arq_worker, "_clock", lambda: now[0])
    monkeypatch.setattr(nodes.time, "time", lambda: now[0] + 1)
    tried: list[str] = []
    for _ in range(24):  # a day, one catch-up run an hour
        now[0] += 3601
        before = len(queue.jobs)
        await arq_worker.catch_up_skipped_steps_job({"redis": queue})
        for job in queue.jobs[before:]:
            tried.append(job[1][0])
            await arq_worker.classify_asset_job({}, job[1][0])

    stopped = ["cloud-again", "cloud-limit"]  # the daily limit: never given up
    assert [await _marks(i) for i in ids] == [stopped if how == "limit" else [], [], []]
    assert (tried.count(ids[0]) <= 4 or how == "limit") and {ids[1], ids[2]} <= set(tried)


async def test_an_outage_uses_up_no_files_tries(
    tmp_path: Path, cloud: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "note.txt").write_text("Roof plan.", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()), local_only=False)
        db.add(root)
        db.add(Project(name="shed", slug="shed"))
        await db.commit()
        await reconcile_root(db, root)
        asset_id = str(await db.scalar(select(Asset.id)))
    cloud.side_effect = RuntimeError("no connection")
    await arq_worker.extract_and_embed_job({}, asset_id)
    await arq_worker.classify_asset_job({}, asset_id)
    queue = _Keeping()
    now = [1_000_000_000.0]
    monkeypatch.setattr(arq_worker, "_clock", lambda: now[0])
    for _ in range(48):  # two days without the cloud
        now[0] += 3601
        before = len(queue.jobs)
        await arq_worker.catch_up_skipped_steps_job({"redis": queue})
        for job in queue.jobs[before:]:
            await arq_worker.classify_asset_job({}, job[1][0])
    assert await _marks(asset_id) == ["cloud-again"]
    assert 2 <= len(queue.jobs) <= 8  # ever further apart
