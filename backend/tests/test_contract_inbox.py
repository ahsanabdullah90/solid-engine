"""The answers of the Inbox screen match their response models."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from contract import assert_answer
from test_approval_truth import _database, _proposed_move  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.api.routes_ops import AuditLogRead
from app.api.routes_proposals import (
    BatchDecision,
    ProposalDecision,
    ProposalRead,
    SortAgainQueued,
)
from app.db.models import ActionProposal, ProposalStatus
from app.db.session import AsyncSessionLocal
from app.main import app
from app.modules.rules.routes import SmartRuleRead
from app.services import job_queue


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as client:
        return await client.request(method, path, **kwargs)


async def _listed(path: str, model: type) -> list[dict]:
    rows = (await _call("GET", path)).json()
    assert rows, path
    for row in rows:
        assert_answer(model, row)
    return rows


async def test_an_approval_and_its_undo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    await _listed("/api/proposals?status=PROPOSED", ProposalRead)

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})
    assert_answer(ProposalDecision, decided.json())
    assert decided.json()["result"] == "EXECUTED"

    entries = await _listed("/api/audit?limit=50", AuditLogRead)
    moved = next(e for e in entries if e["reversible"])
    undone = await _call("POST", f"/api/audit/{moved['id']}/rollback")
    assert_answer(AuditLogRead, undone.json())
    assert source.exists()


async def test_sorting_again_and_a_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal_id, *_ = await _proposed_move(tmp_path, monkeypatch)
    skipped = await _call(
        "POST",
        "/api/proposals/decide-batch",
        json={"proposal_ids": [str(proposal_id), str(uuid.uuid4())], "approved": True},
    )
    assert_answer(BatchDecision, skipped.json())
    assert [s["reason"] for s in skipped.json()["skipped"]] == [
        "moves are approved one by one",
        "not waiting for a decision",
    ]

    async with AsyncSessionLocal() as db:
        (await db.get(ActionProposal, proposal_id)).status = ProposalStatus.EXPIRED
        await db.commit()
    await _listed("/api/proposals?status=EXPIRED", ProposalRead)
    monkeypatch.setattr(job_queue, "enqueue", AsyncMock())
    again = await _call("POST", f"/api/proposals/{proposal_id}/sort-again")
    assert_answer(SortAgainQueued, again.json())


async def test_a_rule_and_its_switch() -> None:
    project = (await _call("POST", "/api/projects", json={"name": "Alpha"})).json()
    made = await _call(
        "POST",
        "/api/rules",
        json={"name": "bills", "ext": ".pdf", "target_type": "PROJECT", "target_id": project["id"]},
    )
    assert_answer(SmartRuleRead, made.json())
    (rule,) = await _listed("/api/rules", SmartRuleRead)
    toggled = await _call("PATCH", f"/api/rules/{rule['id']}/toggle")
    assert_answer(SmartRuleRead, toggled.json())
