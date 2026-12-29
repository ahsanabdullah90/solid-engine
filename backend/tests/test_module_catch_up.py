"""A file read while a module was off ends up as if the module had never been off.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import selectinload

from app.api import routes_ops, routes_proposals
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetStatus,
    Base,
    DuplicateGroup,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_expiry import TrackedExpiry
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services import module_state
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


async def _fresh_database() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    await _fresh_database()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _set_off(*modules: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value=list(modules)))
        await db.commit()


async def _scan(folder: Path, files: dict[str, str]) -> list[uuid.UUID]:
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()))
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        return list((await db.scalars(select(Asset.id).order_by(Asset.filename))).all())


async def _read(ids: list[uuid.UUID], ctx: Any = None) -> None:
    for asset_id in ids:
        result = await arq_worker.extract_and_embed_job(ctx or {}, str(asset_id))
        assert result["status"] == "indexed", result


async def _scan_and_read(folder: Path, files: dict[str, str], ctx: Any = None) -> None:
    await _read(await _scan(folder, files), ctx)


async def _left_out() -> dict[str, list[str]]:
    async with AsyncSessionLocal() as db:
        rows = await db.execute(select(Asset.filename, Asset.skipped_steps))
        return {name: steps for name, steps in rows.all()}


PASSPORT = {"passport.txt": "Passport. Date of expiry: 1 May 2031."}


async def _expiries() -> list[tuple[Any, str]]:
    async with AsyncSessionLocal() as db:
        rows = (await db.scalars(select(TrackedExpiry))).all()
        return sorted((row.expires_on, row.document_type) for row in rows)


async def test_expiry_dates_read_while_off_are_found_when_on_again(tmp_path: Path) -> None:
    await _scan_and_read(tmp_path / "never_off", PASSPORT)
    never_off = await _expiries()
    assert never_off, "the sample must have a date to find"

    await _fresh_database()
    await _set_off("expiry-dates")
    await _scan_and_read(tmp_path / "off", PASSPORT)
    assert await _expiries() == []
    assert await _left_out() == {"passport.txt": ["expiry-dates"]}
    assert "expiry-dates" not in (await arq_worker.catch_up_skipped_steps_job({}))["done"]  # off

    await _set_off()
    assert (await arq_worker.catch_up_skipped_steps_job({}))["done"]["expiry-dates"] == 1
    assert await _expiries() == never_off
    assert await _left_out() == {"passport.txt": []}
    assert (await arq_worker.catch_up_skipped_steps_job({}))["done"]["expiry-dates"] == 0


_WORDS = " ".join(f"word{i} stands in clause {i % 7} of the agreement." for i in range(120))
COPIES = {
    "exact_a.txt": "Exactly the same words in both files.",
    "exact_b.txt": "Exactly the same words in both files.",
    "near_a.txt": _WORDS + " Signed in March.",
    "near_b.txt": _WORDS + " Signed in April.",
}


async def _groups() -> list[tuple[str, list[str]]]:
    async with AsyncSessionLocal() as db:
        names = dict((await db.execute(select(Asset.id, Asset.filename))).all())
        groups = await db.scalars(
            select(DuplicateGroup).options(selectinload(DuplicateGroup.members))
        )
        return sorted(
            (g.match_type.value, sorted(names[m.asset_id] for m in g.members)) for g in groups
        )


async def test_copies_read_while_off_are_compared_when_on_again(tmp_path: Path) -> None:
    await _scan_and_read(tmp_path / "never_off", COPIES)
    never_off = await _groups()
    assert [match for match, _ in never_off] == ["EXACT", "NEAR_TEXT"], never_off

    await _fresh_database()
    await _set_off("duplicates")
    await _scan_and_read(tmp_path / "off", COPIES)
    assert await _groups() == []
    assert set(map(tuple, (await _left_out()).values())) == {("duplicates",)}

    await _set_off()
    assert (await arq_worker.catch_up_skipped_steps_job({}))["done"]["duplicates"] == 4
    assert await _groups() == never_off
    assert set(map(tuple, (await _left_out()).values())) == {()}


class _Queue:
    """Stands in for Redis: remembers which files were queued for sorting."""

    def __init__(self) -> None:
        self.sorted: list[str] = []

    async def enqueue_job(self, name: str, *args: str, **_: Any) -> None:
        if name == "classify_asset_job":
            self.sorted.append(args[0])

    async def get(self, key: str) -> None:
        return None

    async def set(self, key: str, value: str, **_: Any) -> bool:
        return True

    async def delete(self, key: str) -> None:
        return None

    async def names(self) -> list[str]:
        async with AsyncSessionLocal() as db:
            names = dict((await db.execute(select(Asset.id, Asset.filename))).all())
        return sorted(names[uuid.UUID(asset_id)] for asset_id in self.sorted)


NOTES = {"one.txt": "Notes about the kitchen.", "two.txt": "Notes about the garden."}


async def _make_old(*where: Any) -> None:
    async with AsyncSessionLocal() as db:
        old = datetime.now(UTC) - timedelta(days=2)
        await db.execute(update(Asset).where(*where).values(updated_at=old))
        await db.commit()


async def test_files_read_while_off_are_sorted_when_on_again(tmp_path: Path) -> None:
    never_off = _Queue()
    await _scan_and_read(tmp_path / "never_off", NOTES, {"redis": never_off})
    expected = await never_off.names()
    assert expected == ["one.txt", "two.txt"]

    await _fresh_database()
    await _set_off("sorting")
    queue = _Queue()
    await _scan_and_read(tmp_path / "off", NOTES, {"redis": queue})
    assert queue.sorted == []
    assert await _left_out() == {"one.txt": ["sorting"], "two.txt": ["sorting"]}

    await _set_off()
    await _make_old()  # weeks have passed: the stale sweep must leave these to the catch-up
    swept = await arq_worker.stale_asset_sweep_job({"redis": queue})
    assert swept == {"requeued": 0, "failed": 0} and queue.sorted == []

    assert (await arq_worker.catch_up_skipped_steps_job({"redis": queue}))["done"]["sorting"] == 2
    assert await queue.names() == expected
    assert await _left_out() == {"one.txt": [], "two.txt": []}
    assert (await arq_worker.catch_up_skipped_steps_job({"redis": queue}))["done"]["sorting"] == 0


async def test_copies_scanned_while_off_and_read_when_on_are_still_compared_exactly(
    tmp_path: Path,
) -> None:
    await _set_off("duplicates")
    ids = await _scan(tmp_path / "files", COPIES)
    await _set_off()  # switched on before any file was read
    await _read(ids)
    assert [match for match, _ in await _groups()] == ["EXACT", "NEAR_TEXT"]


async def test_files_on_an_unplugged_drive_keep_their_mark_and_do_not_block_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arq_worker, "CATCH_UP_BATCH", 1)
    await _set_off("duplicates")
    gone = {"a_gone.txt": "Words on the other drive."}
    await _scan_and_read(tmp_path / "files", {**gone, **COPIES})
    (tmp_path / "files" / "a_gone.txt").rename(tmp_path / "unplugged.txt")
    await _make_old(Asset.filename == "a_gone.txt")  # first in line
    await _set_off()

    done = (await arq_worker.catch_up_skipped_steps_job({}))["done"]["duplicates"]

    assert done == 4
    assert [match for match, _ in await _groups()] == ["EXACT", "NEAR_TEXT"]
    assert (await _left_out())["a_gone.txt"] == ["duplicates"]


async def test_a_file_linked_by_hand_while_off_is_not_sorted_again(tmp_path: Path) -> None:
    await _set_off("sorting")
    queue = _Queue()
    await _scan_and_read(tmp_path / "off", NOTES, {"redis": queue})
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(Asset).where(Asset.filename == "one.txt").values(status=AssetStatus.LINKED)
        )
        await db.execute(
            update(Asset).where(Asset.filename == "two.txt").values(status=AssetStatus.ERROR)
        )
        await db.commit()
    await _set_off()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})
    assert queue.sorted == []
    assert await _left_out() == {"one.txt": [], "two.txt": ["sorting"]}


async def test_a_large_backlog_is_queued_a_few_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arq_worker, "CATCH_UP_BATCH", 1)
    await _set_off("sorting")
    queue = _Queue()
    await _scan_and_read(tmp_path / "off", NOTES, {"redis": queue})
    await _set_off()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})
    assert len(queue.sorted) == 1


async def _allow_cloud() -> None:
    """A cloud send can only be approved for a folder that allows cloud AI."""
    async with AsyncSessionLocal() as db:
        await db.execute(update(WatchedRoot).values(local_only=False))
        await db.commit()


async def test_a_queued_sort_and_an_approved_cloud_send_wait_for_the_catch_up(
    tmp_path: Path,
) -> None:
    queue = _Queue()
    await _scan_and_read(tmp_path / "files", NOTES, {"redis": _Queue()})
    await _allow_cloud()
    async with AsyncSessionLocal() as db:
        first, second = (await db.scalars(select(Asset).order_by(Asset.filename))).all()
        proposal = ActionProposal(
            asset_id=second.id,
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.PROPOSED,
            payload={},
        )
        db.add(proposal)
        await db.commit()
        first_id, proposal_id = str(first.id), proposal.id
    await _set_off("sorting")

    result = await arq_worker.classify_asset_job({"redis": queue}, first_id)  # queued earlier
    async with AsyncSessionLocal() as db:
        await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
        )
    assert result == {"status": "skipped", "reason": "module_off"}
    assert await _left_out() == {"one.txt": ["sorting"], "two.txt": ["cloud-send"]}

    await _set_off()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})
    assert await queue.names() == ["one.txt", "two.txt"]


async def _approve_cloud_send_with_sorting_off(tmp_path: Path) -> tuple[uuid.UUID, _Queue]:
    """One file a local sort has linked, whose cloud send is approved while Sorting is off."""
    await _scan_and_read(tmp_path / "files", {"one.txt": "Notes."}, {"redis": _Queue()})
    await _allow_cloud()
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset))
        asset.status = AssetStatus.LINKED
        proposal = ActionProposal(
            asset_id=asset.id,
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.PROPOSED,
            payload={},
        )
        db.add(proposal)
        await db.commit()
        asset_id, proposal_id = asset.id, proposal.id
    await _set_off("sorting")
    async with AsyncSessionLocal() as db:
        await routes_proposals.decide_proposal(
            proposal_id, routes_proposals.ProposalDecisionRequest(approved=True), db
        )
    return asset_id, _Queue()


async def test_an_approved_cloud_send_of_a_locally_linked_file_is_still_queued(
    tmp_path: Path,
) -> None:
    _, queue = await _approve_cloud_send_with_sorting_off(tmp_path)
    await _set_off()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})
    assert await queue.names() == ["one.txt"]
    assert await _left_out() == {"one.txt": ["cloud-send"]}  # kept until the job has run


async def test_linking_by_hand_afterwards_takes_the_owed_cloud_send_away(
    tmp_path: Path,
) -> None:
    asset_id, queue = await _approve_cloud_send_with_sorting_off(tmp_path)
    async with AsyncSessionLocal() as db:
        project = Project(name="Renovation", slug="renovation")
        db.add(project)
        await db.commit()
        link = routes_ops.ManualLinkRequest(
            target_type=LinkTargetType.PROJECT, target_id=project.id
        )
        await routes_ops.link_asset_manually(asset_id, link, db)
    await _set_off()
    await arq_worker.catch_up_skipped_steps_job({"redis": queue})
    assert queue.sorted == []


async def test_a_second_run_waits_for_the_first() -> None:
    async with arq_worker._catching_up:
        result = await arq_worker.catch_up_skipped_steps_job({})
    assert result == {"status": "skipped", "reason": "already_running"}


async def test_a_large_expiry_backlog_leaves_time_for_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow_expiry(db: Any, asset: Asset) -> bool:
        await asyncio.sleep(0.3)
        return True

    await _set_off("expiry-dates", "duplicates")
    await _scan_and_read(tmp_path / "files", COPIES)
    await _set_off()
    monkeypatch.setattr(arq_worker, "_expiry_step", slow_expiry)
    monkeypatch.setattr(arq_worker, "CATCH_UP_BUDGET_SECONDS", 1.2)

    done = (await arq_worker.catch_up_skipped_steps_job({}))["done"]

    assert done["expiry-dates"] < 4  # stopped at its half
    assert done["duplicates"] > 0
