"""Approving a suggestion makes the link itself, whatever the Rules switch says."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_module_switch import _set_off

from app.api import routes_proposals
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.main import app
from app.modules.sorting import workflow
from app.services.executor import SafeExecutor
from app.services.privacy import linked_to_private_category
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker


async def _proposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, move: bool
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """(proposal, asset, private category) of a suggestion made by the real workflow."""
    watched = tmp_path / "watched"
    (watched / "health").mkdir(parents=True)
    (watched / "scan.txt").write_text("Blood test", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(watched.resolve()))
        health = Category(name="Health", is_sensitive=True)
        db.add_all([root, health])
        await db.commit()
        await reconcile_root(db, root)
        asset_id = await db.scalar(select(Asset.id))
        health_id = health.id
    await arq_worker.fill_missing_hashes_job({})  # a read file has its SHA-256

    async def classify(state: Any) -> dict[str, Any]:
        cls = {"target_type": "CATEGORY", "target_id": str(health_id), "confidence": 0.99}
        if move:
            cls["suggested_move_folder"] = str((watched / "health").resolve())
        return {"classification": cls, "classification_source": "DEEPSEEK", "sort_method": "guess"}

    monkeypatch.setattr(settings, "approval_mode", "manual")  # nothing is linked until approved
    monkeypatch.setattr(workflow, "local_vlm_classify_node", classify)
    result = await workflow.run_file_workflow(str(asset_id))
    assert result.get("proposal_id"), result.get("final_status")
    return uuid.UUID(result["proposal_id"]), asset_id, health_id


async def _approve(proposal_id: uuid.UUID, *, bulk: bool) -> None:
    async with AsyncSessionLocal() as db:
        if bulk:
            answer = await routes_proposals.decide_proposals_batch(
                routes_proposals.BatchDecisionRequest(proposal_ids=[proposal_id], approved=True), db
            )
            assert answer["decided"] == 1, answer
        else:
            answer = await routes_proposals.decide_proposal(
                proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
            )
            assert answer["result"] == "EXECUTED", answer


async def _links() -> list[tuple[uuid.UUID, bool]]:
    async with AsyncSessionLocal() as db:
        return [(x.target_id, x.verified_by_user) for x in await db.scalars(select(AssetLink))]


async def _state(asset_id: uuid.UUID) -> tuple[AssetStatus, bool]:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        return asset.status, await linked_to_private_category(db, asset_id)


@pytest.mark.parametrize(("move", "bulk"), [(False, False), (False, True), (True, False)])
async def test_with_rules_off_approving_still_makes_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: bool, bulk: bool
) -> None:
    await _set_off(["rules"])
    proposal_id, asset_id, health_id = await _proposed(tmp_path, monkeypatch, move=move)
    assert await _links() == []

    await _approve(proposal_id, bulk=bulk)

    assert await _links() == [(health_id, True)]
    assert await _state(asset_id) == (AssetStatus.LINKED, True)


async def test_undoing_the_move_takes_the_link_back_with_rules_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _set_off(["rules"])
    proposal_id, asset_id, _ = await _proposed(tmp_path, monkeypatch, move=True)
    await _approve(proposal_id, bulk=False)

    async with AsyncSessionLocal() as db:
        entry = await db.scalar(select(AuditLog).where(AuditLog.action_type == "MOVE"))
        await SafeExecutor.rollback_audit_log(db, entry.id)

    assert await _links() == []
    assert (await _state(asset_id))[0] == AssetStatus.INBOX


async def test_a_target_deleted_since_leaves_the_file_in_the_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, asset_id, health_id = await _proposed(tmp_path, monkeypatch, move=False)
    async with AsyncSessionLocal() as db:
        await db.delete(await db.get(Category, health_id))
        await db.commit()

    await _approve(proposal_id, bulk=False)

    assert await _links() == []
    assert (await _state(asset_id))[0] == AssetStatus.INBOX
    async with AsyncSessionLocal() as db:
        assert (await db.get(ActionProposal, proposal_id)).status == ProposalStatus.EXECUTED


async def _lines() -> list[str]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as web:
        report = (await web.get("/api/system/check")).json()
    return [r["title"] for r in report["recommendations"] if r["id"] == "filed_without_link"]


async def test_files_filed_with_no_link_are_counted_and_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, asset_id, _ = await _proposed(tmp_path, monkeypatch, move=False)
    await _approve(proposal_id, bulk=False)
    assert await _lines() == []  # filed with a link: nothing to say
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AssetLink))  # filed with no link, as the old approval left it
        await db.commit()

    assert await _lines() == ["1 file is marked as filed with no project or category"]
    assert await _links() == []
    assert (await _state(asset_id))[0] == AssetStatus.LINKED
