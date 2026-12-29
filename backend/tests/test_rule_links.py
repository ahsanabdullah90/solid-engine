"""Sorting reaches Rules only through two links in app/links.py, and asks the switch itself.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from test_approval_truth import _decide, _proposed_move

from app import links
from app.config import settings
from app.db.models import Asset, AssetLink, Base, LinkSource, Project, WatchedRoot
from app.db.models_rules import SmartRule
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.sorting import workflow
from app.services import module_state
from app.watcher.reconciler import reconcile_root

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


async def test_a_rule_still_matches_through_the_workflow(tmp_path: Path) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    (watched / "invoice 7.txt").write_text("A made-up invoice", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(watched.resolve()))
        project = Project(name="Renovation", slug="renovation")
        db.add_all([root, project])
        await db.commit()
        db.add(
            SmartRule(
                name="Invoices",
                filename_glob="invoice*",
                target_type="PROJECT",
                target_id=project.id,
            )
        )
        await db.commit()
        await reconcile_root(db, root)
        asset_id = await db.scalar(select(Asset.id))

    result = await workflow.run_file_workflow(str(asset_id))

    assert result["classification_source"] == LinkSource.RULE.value
    assert result["sort_method"] == "rule"


async def test_an_approval_still_teaches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal_id, _, _, _ = await _proposed_move(tmp_path, monkeypatch)
    assert (await _decide(proposal_id))["result"] == "EXECUTED"
    async with AsyncSessionLocal() as db:
        learned = await db.scalar(select(AssetLink).where(AssetLink.verified_by_user.is_(True)))
    assert learned is not None  # the link is now marked as confirmed by the owner


async def test_a_failure_while_learning_still_reports_the_move_as_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, watched, _ = await _proposed_move(tmp_path, monkeypatch)
    learn = AsyncMock(side_effect=RuntimeError("learning broke"))
    monkeypatch.setattr(links.learn_from_approval, "_value", learn)

    assert (await _decide(proposal_id))["result"] == "EXECUTED"

    learn.assert_awaited_once()
    assert (watched / "project" / "plan.txt").exists()
    assert not source.exists()


async def test_with_rules_off_neither_link_is_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    match, learn = AsyncMock(return_value=None), AsyncMock()
    monkeypatch.setattr(links.match_rules, "_value", match)
    monkeypatch.setattr(links.learn_from_approval, "_value", learn)
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value=["rules"]))
        await db.commit()

    proposal_id, _, _, _ = await _proposed_move(tmp_path, monkeypatch)
    assert (await _decide(proposal_id))["result"] == "EXECUTED"

    match.assert_not_called()
    learn.assert_not_called()
