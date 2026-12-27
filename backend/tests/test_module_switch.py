"""A switched-off module is not called, and nothing assumes a module is on.

One test per row of SWITCHED_CALLS. Needs a disposable database: RUN_DB_TESTS=1 and a
DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from test_approval_truth import _decide, _proposed_move, _status

from app.api import routes_graph, routes_ops
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetStatus,
    AuditLog,
    Base,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.graph import nodes, rule_fastpath
from app.services import cloud_reconciliation, job_queue, module_state
from app.services import storage_analytics as sa
from app.watcher import reconciler

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _set_off(value: Any) -> None:
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value=value))
        await db.commit()


async def _two_identical_files(tmp_path: Path) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    (watched / "a.txt").write_text("The same words", encoding="utf-8")
    (watched / "b.txt").write_text("The same words", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(watched.resolve()))
        db.add(root)
        await db.commit()
        await reconciler.reconcile_root(db, root)


async def test_no_row_means_on_and_an_unreadable_row_is_never_read_as_on() -> None:
    async with AsyncSessionLocal() as db:
        assert await module_state.is_on(db, "duplicates")
    await _set_off(["duplicates"])
    async with AsyncSessionLocal() as db:
        assert not await module_state.is_on(db, "duplicates")
        assert await module_state.is_on(db, "rules")
    for broken in ("duplicates", {"duplicates": True}, [1]):
        await _set_off(broken)
        async with AsyncSessionLocal() as db:
            with pytest.raises(module_state.ModuleStateUnreadable):
                await module_state.is_on(db, "duplicates")


@pytest.mark.parametrize(("off", "calls"), [([], True), (["duplicates"], False)])
async def test_a_scan_compares_exact_copies_only_with_duplicates_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: list[str], calls: bool
) -> None:
    compare = AsyncMock(return_value=None)
    monkeypatch.setattr(reconciler, "detect_exact_duplicates", compare)
    await _set_off(off)
    await _two_identical_files(tmp_path)
    assert compare.called is calls
    async with AsyncSessionLocal() as db:
        assert len((await db.scalars(select(Asset.id))).all()) == 2  # listed either way


async def test_linking_by_hand_works_and_learns_nothing_with_rules_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    learn = AsyncMock()
    monkeypatch.setattr(routes_ops, "record_user_feedback", learn)
    await _two_identical_files(tmp_path)
    await _set_off(["rules"])
    async with AsyncSessionLocal() as db:
        project = Project(name="Renovation", slug="renovation")
        db.add(project)
        await db.commit()
        asset_id = await db.scalar(select(Asset.id).limit(1))
        result = await routes_ops.link_asset_manually(
            asset_id,
            routes_ops.ManualLinkRequest(target_type=LinkTargetType.PROJECT, target_id=project.id),
            db,
        )
    assert result["status"] == AssetStatus.LINKED.value
    assert result["feedback"]["learned_rule_id"] is None
    learn.assert_not_called()


async def test_sorting_runs_without_rules_when_rules_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = AsyncMock(return_value=None)
    monkeypatch.setattr(rule_fastpath, "match_smart_rules", match)
    await _set_off(["rules"])
    assert await rule_fastpath.rule_fastpath_node({"filename": "a.txt"}) == {}
    match.assert_not_called()


async def test_with_sorting_off_a_waiting_approval_can_be_approved_and_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, watched, _ = await _proposed_move(tmp_path, monkeypatch)
    learn = AsyncMock()
    monkeypatch.setattr(nodes, "learn_from_approval", learn)
    await _set_off(["sorting", "rules"])

    result = await _decide(proposal_id)

    assert result["result"] == "EXECUTED"
    assert (watched / "project" / "plan.txt").exists()
    learn.assert_not_called()  # the approval works and teaches nothing
    async with AsyncSessionLocal() as db:
        audit_id = await db.scalar(select(AuditLog.id).where(AuditLog.proposal_id == proposal_id))
        await routes_ops.rollback_action(audit_id, db)
    assert source.exists()


async def test_with_sorting_off_a_waiting_approval_can_be_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    await _set_off(["sorting"])
    async with AsyncSessionLocal() as db:
        await routes_graph.decide_proposal(
            proposal_id, routes_graph.ProposalDecisionRequest(approved=False), db
        )
    assert await _status(proposal_id) == ProposalStatus.REJECTED
    assert source.exists()


@pytest.mark.parametrize(("off", "queued"), [([], 1), (["sorting"], 0)])
async def test_an_approved_cloud_send_is_queued_only_with_sorting_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: list[str], queued: int
) -> None:
    enqueue = AsyncMock()
    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    await _two_identical_files(tmp_path)
    async with AsyncSessionLocal() as db:
        proposal = ActionProposal(
            asset_id=await db.scalar(select(Asset.id).limit(1)),
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.PROPOSED,
            payload={},
        )
        db.add(proposal)
        await db.commit()
        proposal_id = proposal.id
    await _set_off(off)
    async with AsyncSessionLocal() as db:
        await routes_graph.decide_proposal(
            proposal_id, routes_graph.ProposalDecisionRequest(approved=True), db
        )
    assert await _status(proposal_id) == ProposalStatus.APPROVED  # kept either way
    assert enqueue.await_count == queued


async def test_with_cloud_storage_off_an_offloaded_file_is_not_purged_or_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = Mock()
    monkeypatch.setattr(cloud_reconciliation, "fetch_rclone_inventory", fetch)
    monkeypatch.setattr(sa, "purge_block_reason", lambda *_: None)
    path = tmp_path / settings.quarantine_dir_name / "cloud_offload" / "old.txt"
    asset = Asset(id=uuid.uuid4(), full_path=str(path))
    await _set_off(["cloud-storage"])
    async with AsyncSessionLocal() as db:
        reason = await sa.purge_check(db, asset, str(tmp_path), None)
    assert reason == "Cloud storage is switched off, so the cloud copy cannot be checked"
    fetch.assert_not_called()
