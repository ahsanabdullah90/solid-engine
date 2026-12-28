# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""The answers of the Projects & Hub screen and the chat match their response models."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from contract import assert_answer
from sqlalchemy import select
from test_contract_quarantine import _watched, client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.api.routes_indexing import AssetIndexResult
from app.api.routes_ops import LinkResult
from app.db.models_incidents import SystemIncident
from app.db.session import AsyncSessionLocal
from app.modules.chat.routes import ChatAnswer
from app.modules.sorting.routes import ClassifyResult
from app.modules.timeline.routes_timeline import ProjectTimeline, WeeklyDigest


async def _project(client: httpx.AsyncClient) -> str:
    return (await client.post("/api/projects", json={"name": "Alpha"})).json()["id"]


async def test_a_file_indexed_classified_and_linked(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    ids = await _watched(client, tmp_path, "plan.txt", "gone.txt")
    project = await _project(client)

    indexed = await client.post(f"/api/assets/{ids['plan.txt']}/index")
    assert indexed.status_code == 200, indexed.text
    assert_answer(AssetIndexResult, indexed.json())
    assert "reason" not in indexed.json()  # only a skipped or deferred file says why

    (tmp_path / "gone.txt").unlink()
    skipped = (await client.post(f"/api/assets/{ids['gone.txt']}/index")).json()
    assert_answer(AssetIndexResult, skipped)
    assert skipped == {"status": "skipped", "reason": "asset_missing"}

    classified = await client.post(f"/api/assets/{ids['plan.txt']}/classify")
    assert classified.status_code == 200, classified.text
    assert_answer(ClassifyResult, classified.json())

    linked = await client.post(
        f"/api/assets/{ids['plan.txt']}/link",
        json={"target_type": "PROJECT", "target_id": project},
    )
    assert linked.status_code == 200, linked.text
    assert_answer(LinkResult, linked.json())


async def test_the_timeline_and_the_digest(client: httpx.AsyncClient, tmp_path: Path) -> None:
    empty = (await client.get("/api/digest/weekly")).json()
    assert_answer(WeeklyDigest, empty)

    ids = await _watched(client, tmp_path, "plan.txt")
    project = await _project(client)
    await client.post(
        f"/api/assets/{ids['plan.txt']}/link",
        json={"target_type": "PROJECT", "target_id": project},
    )

    timeline = (await client.get(f"/api/projects/{project}/timeline")).json()
    assert_answer(ProjectTimeline, timeline)
    assert timeline["events"]
    digest = (await client.get("/api/digest/weekly")).json()
    assert_answer(WeeklyDigest, digest)
    assert digest["stats"]["active_projects"]


async def test_a_chat_answer(client: httpx.AsyncClient, tmp_path: Path) -> None:
    nothing = (await client.post("/api/chat/ask", json={"question": "where is it?"})).json()
    assert_answer(ChatAnswer, nothing)

    ids = await _watched(client, tmp_path, "plan.txt")
    await client.post(f"/api/assets/{ids['plan.txt']}/index")
    answer = await client.post(
        "/api/chat/ask", json={"question": "words of plan", "provider": "local"}
    )
    assert answer.status_code == 200, answer.text
    assert_answer(ChatAnswer, answer.json())
    assert answer.json()["citations"]


@pytest.mark.parametrize(
    ("failure", "status", "words"),
    [
        (ValueError("Package not found\nmore"), 422, "could not be indexed: Package not found"),
        (ConnectionError("refused"), 503, "database or the queue did not answer"),
    ],
)
async def test_a_file_that_cannot_be_indexed_says_why(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    status: int,
    words: str,
) -> None:
    ids = await _watched(client, tmp_path, "plan.txt")
    before = (await client.get("/api/assets")).json()[0]["status"]

    def fail(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr("app.workers.arq_worker.extract_content_cpu", fail)
    answer = await client.post(f"/api/assets/{ids['plan.txt']}/index")

    assert answer.status_code == status, answer.text
    assert words in answer.json()["detail"]
    assert "more" not in answer.json()["detail"]
    assert (await client.get("/api/assets")).json()[0]["status"] == before
    async with AsyncSessionLocal() as db:
        codes = (await db.scalars(select(SystemIncident.error_code))).all()
    assert codes == ["UNHANDLED_EXCEPTION"]
