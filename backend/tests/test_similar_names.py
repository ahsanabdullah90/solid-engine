"""Names that look alike are reported; only "These are different" writes anything."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from test_module_catch_up import _fresh_database
from test_rename_recovery import pytestmark as db_only

from app.db.models import Category, Project, ProjectStatus
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, engine
from app.main import app
from app.services.similar_names import alike


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Invoices", "invoice"),
        ("Car Insurance", "car-insurance"),
        ("Résumé", "Resume"),
        ("Household papers", "Houshold papers"),
        ("\u06a9\u0650\u062a\u0627\u0628\u06cc\u06ba", "\u06a9\u062a\u0627\u0628\u06cc\u06ba"),
        ("\u0643\u062a\u0627\u0628\u064a\u06ba", "\u06a9\u062a\u0627\u0628\u06cc\u06ba"),
    ],
)
def test_names_that_look_alike(first: str, second: str) -> None:
    assert list(alike([first, second])) == [(0, 1)]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Project A", "Project B"),
        ("Tax 2025", "Tax 2026"),
        ("Building phase II", "Building phase III"),
        ("Warehouse block 1", "Warehouse block 2"),
        ("Invoices in", "Invoices out"),
        ("Gas", "Ga"),
        ("Garden", "Kitchen"),
        ("...", "---"),
    ],
)
def test_names_that_only_belong_to_one_series_or_differ(first: str, second: str) -> None:
    assert list(alike([first, second])) == []


@pytest.fixture
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await _fresh_database()
    yield
    await engine.dispose()


@db_only
@pytest.mark.usefixtures("_database")
async def test_pairs_are_listed_per_kind_and_parent_until_said_to_differ() -> None:
    async with AsyncSessionLocal() as db:
        money = Category(name="Money")
        db.add_all([money, Category(name="Health")])
        await db.flush()
        db.add_all(
            [
                Category(name="Bills", parent_id=money.id),
                Category(name="Bill", parent_id=money.id),
                Category(name="Bills"),  # elsewhere in the tree: not compared
                Project(name="Boat shed", slug="boat-shed"),
                Project(name="Boatshed", slug="boatshed"),
                Project(name="Boat-shed", slug="boat-shed-old", status=ProjectStatus.ARCHIVED),
            ]
        )
        await db.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    ) as web:
        report = (await web.get("/api/names/similar")).json()
        shed = next(p for p in report["pairs"] if p["kind"] == "project")
        bills = next(p for p in report["pairs"] if p["kind"] == "category")
        said = await web.post(
            "/api/names/similar/different", json={"a": shed["b"]["id"], "b": shed["a"]["id"]}
        )
        after = (await web.get("/api/names/similar")).json()

    assert len(report["pairs"]) == 2 and report["more"] == 0
    assert {bills["a"]["path"], bills["b"]["path"]} == {"Money / Bill", "Money / Bills"}
    assert said.status_code == 204 and [p["kind"] for p in after["pairs"]] == ["category"]
    async with AsyncSessionLocal() as db:
        assert len(list((await db.scalars(select(Project.name))).all())) == 3
        assert len(list((await db.scalars(select(Category.name))).all())) == 5
        assert [s.key for s in (await db.scalars(select(AppSetting))).all()] == ["names_not_alike"]
