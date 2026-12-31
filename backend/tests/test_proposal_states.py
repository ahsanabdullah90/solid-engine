"""Approvals (G): a changed file is never moved on an old 'yes'; old approvals expire; sorting can run again."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.api import routes_proposals
from app.db.models import ProposalStatus
from app.modules.sorting import nodes
from app.services import approvals
from app.workers import arq_worker


async def test_fingerprint_matches_the_file_and_changes_when_it_changes(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"first")
    asset = SimpleNamespace(full_path=str(f))
    fp = await approvals.file_fingerprint(asset)  # type: ignore[arg-type]
    proposal = SimpleNamespace(payload=fp)
    assert await approvals.proposal_is_stale(proposal, asset) is False  # type: ignore[arg-type]
    f.write_bytes(b"changed")
    assert await approvals.proposal_is_stale(proposal, asset) is True  # type: ignore[arg-type]


async def test_missing_file_or_missing_fingerprint_is_stale(tmp_path: Path) -> None:
    asset = SimpleNamespace(full_path=str(tmp_path / "gone.txt"))
    assert await approvals.proposal_is_stale(SimpleNamespace(payload={}), asset) is True  # type: ignore[arg-type]
    assert (
        await approvals.proposal_is_stale(
            SimpleNamespace(payload={"file_sha256": "x"}),
            asset,  # type: ignore[arg-type]
        )
        is True
    )


async def test_approval_of_a_changed_file_marks_out_of_date_and_moves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"new content")
    proposal = SimpleNamespace(
        id=uuid.uuid4(),
        asset_id=uuid.uuid4(),
        action_type=nodes.ProposalActionType.MOVE,
        payload={
            "file_sha256": "hash-when-proposed",
            "destination_path": str(tmp_path / "x" / "a.txt"),
        },
        reason=None,
        status=ProposalStatus.PROPOSED,
        decided_at=None,
    )
    asset = SimpleNamespace(id=proposal.asset_id, full_path=str(f))
    moved: list[Any] = []

    class FakeDB:
        async def get(self, model: object, key: object) -> Any:
            return proposal if model is nodes.ActionProposal else asset

        async def execute(self, statement: object) -> Any:
            return SimpleNamespace(rowcount=1)  # the answer was taken

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    class Session:
        async def __aenter__(self) -> FakeDB:
            return FakeDB()

        async def __aexit__(self, *exc: object) -> None:
            return None

    async def fake_move(*args: Any, **kwargs: Any) -> None:
        moved.append(args)

    async def allowed(*args: Any) -> bool:
        return False  # the folder check has its own tests

    monkeypatch.setattr(approvals, "destination_refused", allowed)
    monkeypatch.setattr(approvals, "AsyncSessionLocal", Session)
    monkeypatch.setattr(approvals.SafeExecutor, "move_asset", fake_move)
    state = {"proposal_id": str(proposal.id), "human_decision": {"approved": True}}
    result = await nodes.execute_approved_node(state)  # type: ignore[arg-type]

    assert result["final_status"] == "OUT_OF_DATE"
    assert proposal.status == ProposalStatus.OUT_OF_DATE
    assert moved == []


async def test_expiry_job_expires_only_old_open_proposals(monkeypatch: pytest.MonkeyPatch) -> None:
    old = SimpleNamespace(status=ProposalStatus.PROPOSED, decided_at=None)

    class FakeDB:
        async def scalars(self, stmt: object) -> Any:
            return SimpleNamespace(all=lambda: [old])

        async def execute(self, statement: object) -> Any:
            return SimpleNamespace(rowcount=1)  # the answer was taken

        async def commit(self) -> None:
            return None

    class Session:
        async def __aenter__(self) -> FakeDB:
            return FakeDB()

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", Session)
    result = await arq_worker.expire_proposals_job({})
    assert result == {"expired": 1}
    assert old.status == ProposalStatus.EXPIRED


async def test_sort_again_not_for_a_waiting_proposal() -> None:
    proposal = SimpleNamespace(status=ProposalStatus.PROPOSED, asset_id=uuid.uuid4())

    class FakeDB:
        async def get(self, model: object, key: object) -> Any:
            return proposal

    with pytest.raises(HTTPException) as info:
        await routes_proposals.sort_again(uuid.uuid4(), FakeDB())  # type: ignore[arg-type]
    assert info.value.status_code == 409
