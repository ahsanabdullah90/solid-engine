"""The Inbox tells the truth about an approval, using the app's own graph.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.api import routes_proposals
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    Base,
    Project,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.sorting import workflow
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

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


async def _proposed_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[uuid.UUID, Path, Path, uuid.UUID]:
    """A file with a MOVE proposal waiting, made by the real workflow."""
    watched = tmp_path / "watched"
    (watched / "project").mkdir(parents=True)
    source = watched / "plan.txt"
    source.write_text("Renovation plan", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(watched.resolve()))
        project = Project(name="Renovation", slug="renovation")
        db.add_all([root, project])
        await db.commit()
        await reconcile_root(db, root)
        asset_id = await db.scalar(select(Asset.id))
        project_id, root_id = project.id, root.id
    await arq_worker.fill_missing_hashes_job({})  # a read file has its SHA-256

    async def classify(state: Any) -> dict[str, Any]:
        return {
            "classification": {
                "target_type": "PROJECT",
                "target_id": str(project_id),
                "confidence": 0.99,
                "suggested_move_folder": str((watched / "project").resolve()),
            },
            "classification_source": "DEEPSEEK",
            "sort_method": "guess",
        }

    monkeypatch.setattr(workflow, "local_vlm_classify_node", classify)
    result = await workflow.run_file_workflow(str(asset_id))
    assert result.get("proposal_id"), result
    return uuid.UUID(result["proposal_id"]), source, watched, root_id


async def _decide(proposal_id: uuid.UUID, destination: Path | None = None) -> dict:
    async with AsyncSessionLocal() as db:
        return await routes_proposals.decide_proposal(
            proposal_id,
            routes_proposals.ProposalDecisionRequest(
                approved=True,
                override_destination=str(destination) if destination else None,
            ),
            db,
        )


async def _status(proposal_id: uuid.UUID) -> ProposalStatus:
    async with AsyncSessionLocal() as db:
        return (await db.get(ActionProposal, proposal_id)).status


async def test_after_a_refused_folder_the_owner_can_approve_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, watched, _ = await _proposed_move(tmp_path, monkeypatch)

    refused = await _decide(proposal_id, tmp_path / "elsewhere" / "plan.txt")

    assert refused["result"] == "DESTINATION_REFUSED"
    assert await _status(proposal_id) == ProposalStatus.PROPOSED
    assert source.exists()

    approved = await _decide(proposal_id, watched / "project" / "plan-v2.txt")

    assert approved["result"] == "EXECUTED"
    assert await _status(proposal_id) == ProposalStatus.EXECUTED
    assert (watched / "project" / "plan-v2.txt").exists()
    assert not source.exists()


async def test_an_approval_whose_workflow_already_ended_is_offered_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proposals refused by the earlier version are stuck: approving them did nothing."""
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        thread_id = (await db.get(ActionProposal, proposal_id)).langgraph_thread_id
    await workflow.resume_file_workflow(
        thread_id, {"approved": True, "override_destination": str(tmp_path / "no" / "p.txt")}
    )

    result = await _decide(proposal_id)

    assert result["result"] == "NOT_CARRIED_OUT"
    assert await _status(proposal_id) == ProposalStatus.FAILED  # shown with "Sort again"
    assert source.exists()


async def test_a_move_approved_after_a_rename_does_not_undo_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, watched, root_id = await _proposed_move(tmp_path, monkeypatch)
    renamed = watched / "plan 2027.txt"
    source.rename(renamed)
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, root_id))

    result = await _decide(proposal_id)

    assert result["result"] == "OUT_OF_DATE"
    assert await _status(proposal_id) == ProposalStatus.OUT_OF_DATE
    assert renamed.exists()
    assert list((watched / "project").iterdir()) == []


async def test_bulk_approval_counts_only_what_was_really_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing_happens(thread_id: str, decision: dict) -> dict:
        return {"final_status": "OUT_OF_DATE"}

    proposal_id, _, _, _ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        proposal = await db.get(ActionProposal, proposal_id)
        proposal.action_type = routes_proposals.ProposalActionType.LINK
        await db.commit()
    monkeypatch.setattr(routes_proposals, "resume_file_workflow", nothing_happens)

    async with AsyncSessionLocal() as db:
        result = await routes_proposals.decide_proposals_batch(
            routes_proposals.BatchDecisionRequest(proposal_ids=[proposal_id], approved=True), db
        )

    assert result["decided"] == 0
    assert [s["proposal_id"] for s in result["skipped"]] == [str(proposal_id)]
