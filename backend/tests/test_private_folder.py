"""A folder made private: nothing of it goes to the cloud, whatever was waiting or approved.

Needs a disposable database, like test_approval_truth.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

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
from app.db.session import AsyncSessionLocal
from app.main import app
from app.modules.sorting import nodes, workflow
from app.modules.sorting.send_gate import unless_now_private
from app.services import job_queue
from app.services.privacy import cloud_consent_block


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as client:
        return await client.request(method, path, **kwargs)


async def _folder(local_only: bool, *sends: ProposalStatus) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A folder with one unreadable picture per send, each send in the given state."""
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="p", root_path=f"/nowhere/{uuid.uuid4()}", local_only=local_only)
        db.add(root)
        # Something a cloud model may choose from: with nothing, none is called at all.
        db.add(Project(name=f"shed {root.root_path[-8:]}", slug=root.root_path[-12:]))
        await db.flush()
        ids = []
        for n, state in enumerate(sends):
            asset = Asset(
                root_id=root.id,
                full_path=f"{root.root_path}/{n}.jpg",
                filename=f"{n}.jpg",
                ext=".jpg",
            )
            db.add(asset)
            await db.flush()
            send = ActionProposal(
                asset_id=asset.id,
                action_type=ProposalActionType.CLOUD_SEND,
                status=state,
                payload={"filename": asset.filename},
            )
            db.add(send)
            await db.flush()
            ids.append(send.id)
        await db.commit()
        return root.id, ids


async def _states(ids: list[uuid.UUID]) -> list[ProposalStatus]:
    async with AsyncSessionLocal() as db:
        return [(await db.get(ActionProposal, i)).status for i in ids]


async def _asset_of(proposal_id: uuid.UUID) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        return (await db.get(ActionProposal, proposal_id)).asset_id


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Both cloud models look set up; returns the calls that reached them."""
    calls: list[str] = []

    async def claude(**kw: Any) -> Any:
        calls.append("claude")
        return {}, 1, 1

    async def deepseek(**kw: Any) -> Any:
        calls.append("deepseek")
        return {}, 1, 1

    async def local(state: Any) -> dict[str, Any]:
        return {"classification": {"target_type": "NONE", "confidence": 0.0}}

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "deepseek_api_key", "test-key")
    monkeypatch.setattr(nodes, "review_with_claude", claude)
    monkeypatch.setattr(nodes, "classify_with_deepseek", deepseek)
    monkeypatch.setattr(workflow, "local_vlm_classify_node", local)
    return calls


async def test_waiting_and_approved_sends_are_withdrawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_queue, "enqueue", AsyncMock())
    root_id, ids = await _folder(False, ProposalStatus.PROPOSED, ProposalStatus.APPROVED)
    _, other = await _folder(False, ProposalStatus.PROPOSED)

    changed = await _call("PATCH", f"/api/roots/{root_id}", json={"local_only": True})

    assert changed.status_code == 200 and changed.json()["local_only"] is True
    assert await _states(ids) == [ProposalStatus.REJECTED, ProposalStatus.REJECTED]
    assert await _states(other) == [ProposalStatus.PROPOSED]  # another folder's is untouched
    # Allowing cloud AI again does not bring an old Send back.
    await _call("PATCH", f"/api/roots/{root_id}", json={"local_only": False})
    assert await _states(ids) == [ProposalStatus.REJECTED, ProposalStatus.REJECTED]


async def _as_text_file(asset_id: uuid.UUID) -> None:
    """A read text file, which would be sent if its folder allowed it: no picture rule in the way."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        asset.ext, asset.extracted_text_preview = ".txt", "planks and paint"
        asset.status = AssetStatus.INDEXED  # a file not read yet is never sent
        await db.commit()


async def test_a_sort_queued_before_the_folder_became_private_stays_local(
    cloud: list[str],
) -> None:
    root_id, ids = await _folder(False, ProposalStatus.APPROVED)
    asset_id = await _asset_of(ids[0])
    await _as_text_file(asset_id)

    await _call("PATCH", f"/api/roots/{root_id}", json={"local_only": True})
    await workflow.run_file_workflow(str(asset_id))  # the job queued before the change

    assert cloud == []


async def test_a_run_already_under_way_looks_again_before_it_sends(
    cloud: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root_id, ids = await _folder(False, ProposalStatus.APPROVED)

    async def made_private_meanwhile(state: Any) -> dict[str, Any]:
        await _call("PATCH", f"/api/roots/{root_id}", json={"local_only": True})
        return {}  # the run still believes the folder allows cloud AI

    monkeypatch.setattr(workflow, "rule_fastpath_node", made_private_meanwhile)
    asset_id = await _asset_of(ids[0])
    await _as_text_file(asset_id)

    await workflow.run_file_workflow(str(asset_id))

    assert cloud == []


async def test_a_run_that_does_not_know_its_file_sends_nothing(cloud: list[str]) -> None:
    gated = unless_now_private(nodes.claude_escalate_node, "claude_tried")

    choice = {"target_type": "PROJECT", "target_id": str(uuid.uuid4()), "name": "Shed"}

    out = await gated({"filename": "a.txt", "full_path": "/x/a.txt", "candidates": [choice]})

    assert cloud == [] and out == {"claude_tried": True}


async def test_a_send_cannot_be_approved_for_a_private_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueue = AsyncMock()
    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    _, one = await _folder(True, ProposalStatus.PROPOSED)
    _, two = await _folder(True, ProposalStatus.PROPOSED)

    single = await _call("POST", f"/api/proposals/{one[0]}/decide", json={"approved": True})
    batch = await _call(
        "POST",
        "/api/proposals/decide-batch",
        json={"proposal_ids": [str(two[0])], "approved": True},
    )

    assert single.status_code == 409 and "private" in single.json()["detail"]
    assert batch.json()["decided"] == 0 and "private" in batch.json()["skipped"][0]["reason"]
    assert await _states(one + two) == [ProposalStatus.REJECTED, ProposalStatus.REJECTED]
    enqueue.assert_not_called()


async def test_keeping_one_picture_local_keeps_the_whole_folders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_queue, "enqueue", AsyncMock())
    _, ids = await _folder(False, ProposalStatus.PROPOSED, ProposalStatus.PROPOSED)

    await _call(
        "POST",
        f"/api/proposals/{ids[0]}/decide",
        json={"approved": False, "keep_folder_local": True},
    )

    assert await _states(ids) == [ProposalStatus.REJECTED, ProposalStatus.REJECTED]


async def test_a_private_folder_is_not_asked_about() -> None:
    _, ids = await _folder(True, ProposalStatus.EXECUTED)  # nothing open or approved
    asset_id = await _asset_of(ids[0])

    async with AsyncSessionLocal() as db:
        blocked = await cloud_consent_block(db, await db.get(Asset, asset_id))
        sends = (await db.scalars(select(ActionProposal.status))).all()

    assert blocked and sends == [ProposalStatus.EXECUTED]
