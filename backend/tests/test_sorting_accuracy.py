# ruff: noqa: F811  (the test takes the imported "client" fixture by name)
"""The accuracy report: fixed rows give exact numbers, and no cloud is asked."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import delete
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.config import settings
from app.db import models, suggestions
from app.db.session import AsyncSessionLocal, engine
from app.services import llm_clients

pytestmark = [needs_database]


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


async def test_fixed_rows_give_exact_numbers(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("the report must not touch a cloud")

    # Every cloud model is reached through one of these.
    for name in ("classify_with_deepseek", "review_with_claude"):
        monkeypatch.setattr(llm_clients, name, never)
    mark = uuid.uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        await db.execute(delete(models.Suggestion))
        project = models.Project(name=f"Acc {mark}", slug=f"acc-{mark}")
        db.add(project)
        await db.flush()
        asset = models.Asset(
            full_path=f"/nowhere/{mark}.txt", filename=f"{mark}.txt", ext=".txt", size_bytes=1
        )
        root = models.WatchedRoot(name=mark, root_path=f"/nowhere/{mark}", local_only=True)
        db.add(root)
        await db.flush()
        asset.root_id = root.id
        db.add(asset)
        await db.flush()
        rows = [
            ("claude", suggestions.APPROVED, "PROJECT", project.id),
            ("claude", suggestions.LINKED, "PROJECT", project.id),
            ("claude", suggestions.REJECTED, "CATEGORY", uuid.uuid4()),
            ("claude", None, "PROJECT", project.id),
            ("rule", suggestions.UNDONE, "PROJECT", project.id),
            ("rule", suggestions.UNLINKED, "CATEGORY", uuid.uuid4()),
            ("rule", suggestions.LINKED_ELSEWHERE, "CATEGORY", uuid.uuid4()),
        ]
        db.add_all(
            models.Suggestion(
                asset_id=asset.id,
                target_type=models.LinkTargetType(kind),
                target_id=target,
                confidence=0.5 if outcome is None else 0.9,
                method=method,
                outcome=outcome,
            )
            for method, outcome, kind, target in rows
        )
        await db.commit()

    answer = await client.get("/api/sorting/accuracy")

    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "right": 2,
        "wrong": 4,
        "not_judged": 1,
        "auto_limit": settings.auto_link_confidence_threshold,
        "methods": [
            {"method": "claude", "sure": True, "right": 2, "wrong": 1, "not_judged": 0},
            {"method": "claude", "sure": False, "right": 0, "wrong": 0, "not_judged": 1},
            {"method": "rule", "sure": True, "right": 0, "wrong": 3, "not_judged": 0},
        ],
        "projects": [
            {
                "project_id": str(project.id),
                "name": f"Acc {mark}",
                "right": 2,
                "wrong": 1,
                "not_judged": 1,
                "auto_limit": settings.auto_link_confidence_threshold,
                "proposal": None,
                "no_step_good": False,
            }
        ],
    }
