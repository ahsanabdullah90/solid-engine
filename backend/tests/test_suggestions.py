"""Every suggestion is kept, however sure it was, with what the owner then decided."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_links import _approve, _proposed
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import Stopped, _stop_at_move, _undo
from test_move_journal import _settle
from test_unlink import _filed, _project, _web

from app.api import routes_ops, routes_proposals
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AuditLog,
    LinkTargetType,
    Project,
    Suggestion,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.modules.sorting import nodes, workflow
from app.services.root_removal import remove_watched_root


async def _sort(asset_id: uuid.UUID, target: Any, confidence: float, **state: Any) -> None:
    """The last sorting step for one answer."""
    await nodes.apply_or_propose_node(
        {  # type: ignore[typeddict-item]
            "asset_id": str(asset_id),
            "classification": {
                "target_type": "PROJECT",
                "target_id": str(target),
                "confidence": confidence,
            },
            "classification_source": "DEEPSEEK",
            "sort_method": "deepseek",
            **state,
        }
    )


async def _rows() -> list[tuple[uuid.UUID, str, float, str | None]]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(select(Suggestion).order_by(Suggestion.created_at))
        return [(r.target_id, r.method, r.confidence, r.outcome) for r in rows]


async def _file(tmp_path: Path, *projects: Project) -> uuid.UUID:
    """An unfiled file, and the projects it could go to."""
    asset_id, _, _ = await _filed(tmp_path)
    async with AsyncSessionLocal() as db:
        db.add_all(projects)
        await db.commit()
    return asset_id


async def _link(asset_id: uuid.UUID, project: Project) -> None:
    async with AsyncSessionLocal() as db:
        body = routes_ops.ManualLinkRequest(
            target_type=LinkTargetType.PROJECT, target_id=project.id
        )
        await routes_ops.link_asset_manually(asset_id, body, db)


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_put(*_: Any) -> None:
        return None

    monkeypatch.setattr(nodes.sort_cache, "put_cached", no_put)
    monkeypatch.setattr(settings, "auto_link_confidence_threshold", 0.85)


async def test_a_low_suggestion_is_kept_once(tmp_path: Path) -> None:
    project = _project("Roof")
    asset_id = await _file(tmp_path, project)

    await _sort(asset_id, project.id, 0.3)
    await _sort(asset_id, project.id, 0.4)  # sorted again, the same answer

    assert await _rows() == [(project.id, "deepseek", 0.4, None)]


async def test_a_made_up_target_is_not_a_suggestion(tmp_path: Path) -> None:
    asset_id = await _file(tmp_path)

    await _sort(asset_id, uuid.uuid4(), 0.99)

    assert await _rows() == []


@pytest.mark.parametrize(
    ("approved", "bulk", "outcome"),
    [(True, False, "approved"), (True, True, "approved"), (False, False, "rejected")],
)
async def test_the_answer_to_a_waiting_link_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approved: bool, bulk: bool, outcome: str
) -> None:
    proposal_id, _, category = await _proposed(tmp_path, monkeypatch, move=False)
    assert [row[3] for row in await _rows()] == [None]

    if approved:
        await _approve(proposal_id, bulk=bulk)
    else:
        async with AsyncSessionLocal() as db:
            await routes_proposals.decide_proposal(
                proposal_id, routes_proposals.ProposalDecisionRequest(approved=False), db
            )

    assert await _rows() == [(category, "guess", 0.99, outcome)]


async def test_a_no_after_the_workflow_ended_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, _ = await _proposed(tmp_path, monkeypatch, move=False)

    async def workflow_already_ended(*_: Any) -> dict:
        return {"final_status": "NOTHING_WAITING"}

    monkeypatch.setattr(routes_proposals, "resume_file_workflow", workflow_already_ended)
    async with AsyncSessionLocal() as db:
        await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=False), db
        )

    assert [row[3] for row in await _rows()] == ["rejected"]


async def test_a_move_recorded_only_at_the_next_start_counts_as_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, _ = await _proposed(tmp_path, monkeypatch, move=True)
    async with AsyncSessionLocal() as db:
        thread = (await db.get(ActionProposal, proposal_id)).langgraph_thread_id
    start_again = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await workflow.resume_file_workflow(thread, {"approved": True})
    start_again()
    assert [row[3] for row in await _rows()] == [None]

    assert await _settle() == 0

    assert [row[3] for row in await _rows()] == ["approved"]


async def test_filing_by_hand_marks_right_and_wrong(tmp_path: Path) -> None:
    roof, tax = _project("Roof"), _project("Tax")
    asset_id = await _file(tmp_path, roof, tax)
    await _sort(asset_id, roof.id, 0.3)
    await _sort(asset_id, tax.id, 0.4)

    await _link(asset_id, tax)

    assert [(row[0], row[3]) for row in await _rows()] == [
        (roof.id, "linked_elsewhere"),
        (tax.id, "linked"),
    ]


async def test_filing_by_hand_keeps_an_earlier_answer_about_another_target(tmp_path: Path) -> None:
    roof, tax = _project("Roof"), _project("Tax")
    asset_id = await _file(tmp_path, roof, tax)
    await _sort(asset_id, roof.id, 0.99, sort_method="guess")
    await _link(asset_id, roof)

    await _link(asset_id, tax)  # it belongs to both

    assert [(row[0], row[3]) for row in await _rows()] == [(roof.id, "linked")]


async def test_a_link_that_is_still_there_is_not_counted_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "approval_mode", "auto")
    roof, tax = _project("Roof"), _project("Tax")
    asset_id = await _file(tmp_path, roof, tax)
    await _sort(asset_id, roof.id, 0.99, sort_method="guess")  # linked without a question

    await _link(asset_id, tax)  # it belongs to both

    assert [(row[0], row[3]) for row in await _rows()] == [(roof.id, None)]


@pytest.mark.parametrize("cut_off", [False, True])
async def test_undoing_the_move_takes_the_approval_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut_off: bool
) -> None:
    proposal_id, _, _ = await _proposed(tmp_path, monkeypatch, move=True)
    await _approve(proposal_id, bulk=False)
    async with AsyncSessionLocal() as db:
        entry = await db.scalar(select(AuditLog).where(AuditLog.action_type == "MOVE"))

    if cut_off:  # the app closes right after the file is back, before the record says so
        start_again = _stop_at_move(monkeypatch, after=True)
        with pytest.raises(Stopped):
            await _undo(entry.id)
        start_again()
        assert await _settle() == 0
    else:
        await _undo(entry.id)

    assert [row[3] for row in await _rows()] == ["undone"]


async def test_undoing_a_move_keeps_the_answer_when_the_link_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the place was taken back: the file was filed there before the move was approved."""
    proposal_id, _, _ = await _proposed(tmp_path, monkeypatch, move=True)
    async with AsyncSessionLocal() as db:
        proposal = await db.get(ActionProposal, proposal_id)
        target = uuid.UUID(proposal.payload["target_id"])
        db.add(
            AssetLink(
                asset_id=proposal.asset_id,
                target_type=LinkTargetType(proposal.payload["target_type"]),
                target_id=target,
            )
        )
        await db.commit()
    await _approve(proposal_id, bulk=False)
    async with AsyncSessionLocal() as db:
        entry = await db.scalar(select(AuditLog).where(AuditLog.action_type == "MOVE"))

    await _undo(entry.id)

    assert [row[3] for row in await _rows()] == ["approved"]
    async with AsyncSessionLocal() as db:
        assert await db.scalar(select(AssetLink.id).where(AssetLink.target_id == target))


async def test_removing_the_link_marks_it_wrong(tmp_path: Path) -> None:
    project = _project("Roof")
    asset_id = await _file(tmp_path, project)
    await _sort(asset_id, project.id, 0.99, sort_method="guess")
    await _link(asset_id, project)

    await _web("DELETE", f"/api/assets/{asset_id}/link/PROJECT/{project.id}")

    assert [row[3] for row in await _rows()] == ["unlinked"]


async def test_deepseeks_answer_is_kept_before_claude_replaces_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project("Roof")
    asset_id = await _file(tmp_path, project)

    async def claude(state: Any) -> dict[str, Any]:
        return {"classification": {}, "sort_method": "claude"}

    monkeypatch.setattr(nodes, "_claude_escalate", claude)
    await nodes.claude_escalate_node(
        {  # type: ignore[typeddict-item]
            "asset_id": str(asset_id),
            "classification": {
                "target_type": "PROJECT",
                "target_id": str(project.id),
                "confidence": 0.5,
            },
            "classification_source": "DEEPSEEK",
        }
    )

    assert await _rows() == [(project.id, "deepseek", 0.5, None)]


async def test_removing_the_folder_clears_them(tmp_path: Path) -> None:
    project = _project("Roof")
    asset_id = await _file(tmp_path, project)
    await _sort(asset_id, project.id, 0.3)

    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, (await db.get(Asset, asset_id)).root_id)
        await remove_watched_root(db, root)

    assert await _rows() == []
