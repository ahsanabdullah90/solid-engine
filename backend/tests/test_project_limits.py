"""A project's own filing limit: what it changes when filing, and how it is set."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_suggestions import _file, _sort
from test_unlink import _project

from app.config import settings
from app.db.models import ActionProposal, Asset, AssetLink, LinkTargetType, Project, Suggestion
from app.db.session import AsyncSessionLocal
from app.main import app
from app.modules.sorting import nodes, routes
from app.services.workload import save_settings


def _screen() -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    )


async def _automatic() -> None:
    async with AsyncSessionLocal() as db:
        await save_settings(db, {"approval_mode": "auto"})


async def _linked(asset_id: uuid.UUID) -> bool:
    async with AsyncSessionLocal() as db:
        return bool(await db.scalar(select(AssetLink.id).where(AssetLink.asset_id == asset_id)))


async def _set(project_id: uuid.UUID, limit: float | None) -> None:
    async with AsyncSessionLocal() as db:
        (await db.get(Project, project_id)).auto_limit = limit
        await db.commit()


@pytest.mark.parametrize(("limit", "filed"), [(None, True), (0.91, False), (0.87, True)])
async def test_below_its_projects_limit_nothing_is_filed_without_asking(
    tmp_path: Path, limit: float | None, filed: bool
) -> None:
    await _automatic()
    house = _project("House")
    asset_id = await _file(tmp_path, house)
    await _set(house.id, limit)

    await _sort(asset_id, house.id, 0.88)  # a fresh answer
    await _sort(asset_id, house.id, 0.88, sort_method="cache", cached_method="claude")

    assert await _linked(asset_id) is filed
    if not filed:  # it waits in the Inbox to be asked about
        async with AsyncSessionLocal() as db:
            assert await db.scalar(
                select(ActionProposal.id).where(ActionProposal.asset_id == asset_id)
            )
    # And no more is asked of a cloud: the hand-up stays at the general limit.
    state = {"classification": {"confidence": 0.88}}
    assert nodes.decide_route_after_deepseek(state) == "apply_or_propose"


async def test_a_rules_answer_keeps_the_general_limit(tmp_path: Path) -> None:
    await _automatic()
    house = _project("House")
    asset_id = await _file(tmp_path, house)
    await _set(house.id, 0.99)

    await _sort(asset_id, house.id, 0.98, sort_method="rule", classification_source="RULE")

    assert await _linked(asset_id)


async def test_local_ai_never_files_whatever_the_limit(tmp_path: Path) -> None:
    await _automatic()
    house = _project("House")
    asset_id = await _file(tmp_path, house)

    await _sort(asset_id, house.id, 0.99, sort_method="local_ai")

    assert not await _linked(asset_id)


async def test_the_database_refuses_a_limit_below_the_general_one(tmp_path: Path) -> None:
    house = _project("House")
    await _file(tmp_path, house)

    with pytest.raises(IntegrityError):
        await _set(house.id, 0.5)


async def _judged(
    project_id: uuid.UUID, asset_id: uuid.UUID, *rows: tuple[float, str, int]
) -> None:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        for confidence, outcome, count in rows:
            db.add_all(
                Suggestion(
                    asset_id=asset.id,
                    target_type=LinkTargetType.PROJECT,
                    target_id=project_id,
                    confidence=confidence,
                    method="claude",
                    outcome=outcome,
                )
                for _ in range(count)
            )
        await db.commit()


async def _row(web: AsyncClient, project_id: uuid.UUID) -> dict:
    report = (await web.get("/api/sorting/accuracy")).json()
    return next(p for p in report["projects"] if p["project_id"] == str(project_id))


async def test_a_limit_is_proposed_applied_only_on_a_yes_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged: list[str] = []

    async def record(action: str, *args: object, **more: object) -> None:
        if action.startswith("project filing limit"):
            logged.append(action)

    monkeypatch.setattr(routes.activity, "record", record)
    house = _project("House")
    asset_id = await _file(tmp_path, house)
    await _judged(house.id, asset_id, (0.86, "rejected", 5), (0.92, "approved", 29))
    url = f"/api/sorting/projects/{house.id}/limit"

    async with _screen() as web:
        row = await _row(web, house.id)
        assert row["auto_limit"] == settings.auto_link_confidence_threshold
        assert row["proposal"] == {
            "present": 0.85,
            "proposed": 0.87,
            "present_right": 29,
            "present_judged": 34,
            "proposed_right": 29,
            "proposed_judged": 29,
        }
        assert (await web.post(url, json={"limit": 0.5})).status_code == 422
        assert (await web.post(url, json={"limit": 0.95})).status_code == 409  # not proposed
        assert logged == []
        assert (await web.post(url, json={"limit": 0.87})).status_code == 204
        row = await _row(web, house.id)

    assert (row["auto_limit"], row["proposal"]) == (0.87, None)
    assert logged == ["project filing limit changed from 0.85 to 0.87"]


async def test_not_now_waits_for_ten_more_answers(tmp_path: Path) -> None:
    house = _project("House")
    asset_id = await _file(tmp_path, house)
    await _judged(house.id, asset_id, (0.86, "rejected", 5), (0.92, "approved", 29))

    async with _screen() as web:
        turned_down = await web.post(f"/api/sorting/projects/{house.id}/limit/not-now")
        assert turned_down.status_code == 204
        await _judged(house.id, asset_id, (0.92, "approved", 9))
        assert (await _row(web, house.id))["proposal"] is None
        await _judged(house.id, asset_id, (0.92, "approved", 1))
        assert (await _row(web, house.id))["proposal"]["proposed"] == 0.87
