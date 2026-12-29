"""A link the owner removed comes back only when the owner says so: sorting may just propose it."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_unlink import _filed, _links, _project, _web

from app.api.routes_ops import ManualLinkRequest, link_asset_manually
from app.config import settings
from app.db.models import ActionProposal, LinkTargetType, Project, ProposalStatus
from app.db.session import AsyncSessionLocal
from app.modules.sorting import nodes


async def _sort(asset_id: uuid.UUID, target: Project, source: str) -> dict[str, Any]:
    """The last sorting step, with an answer sure enough to file the file by itself."""
    state: dict[str, Any] = {
        "asset_id": str(asset_id),
        "classification": {
            "target_type": "PROJECT",
            "target_id": str(target.id),
            "confidence": 0.99,
        },
        "classification_source": source,
    }
    return await nodes.apply_or_propose_node(state)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _auto_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "approval_mode", "auto")
    monkeypatch.setattr(settings, "auto_link_confidence_threshold", 0.85)


@pytest.mark.parametrize("source", ["DEEPSEEK", "RULE"])
async def test_a_removed_link_is_only_proposed_again(tmp_path: Path, source: str) -> None:
    wrong = _project("Wrong one")
    asset_id, _, (address,) = await _filed(tmp_path, wrong)
    await _web("DELETE", address)

    out = await _sort(asset_id, wrong, source)

    assert out["final_status"] == "AWAITING_APPROVAL"
    assert await _links() == []
    async with AsyncSessionLocal() as db:
        (proposal,) = (await db.scalars(select(ActionProposal))).all()
    assert proposal.status == ProposalStatus.PROPOSED
    assert proposal.reason.startswith("You removed this link before.")


async def test_another_target_is_still_filed_by_itself(tmp_path: Path) -> None:
    wrong, other = _project("Wrong one"), _project("Other")
    asset_id, _, (address,) = await _filed(tmp_path, wrong)
    async with AsyncSessionLocal() as db:
        db.add(other)
        await db.commit()
    await _web("DELETE", address)

    out = await _sort(asset_id, other, "DEEPSEEK")

    assert out["final_status"] == "LINKED"
    assert await _links() == [other.id]


async def test_linked_by_hand_since_it_is_sorted_as_usual(tmp_path: Path) -> None:
    project = _project("Right after all")
    asset_id, _, (address,) = await _filed(tmp_path, project)
    await _web("DELETE", address)
    async with AsyncSessionLocal() as db:
        body = ManualLinkRequest(target_type=LinkTargetType.PROJECT, target_id=project.id)
        await link_asset_manually(asset_id, body, db)

    out = await _sort(asset_id, project, "DEEPSEEK")

    assert out["final_status"] == "LINKED"
