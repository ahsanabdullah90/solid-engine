"""Removing a wrong link: the file stays, the link goes everywhere, and the correction is kept."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event, select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import Stopped, _stop_at_move, _undo
from test_move_journal import _settle

from app.api import routes_ops
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    LinkSource,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal, engine
from app.main import app
from app.modules.chat import rag
from app.modules.timeline.health import evaluate_system_health
from app.services.executor import SafeExecutor
from app.watcher.reconciler import mark_missing

SCREENS = {"X-Solid-Request": "1"}  # what the Control Center sends with a change


def _project(name: str) -> Project:
    return Project(name=name, slug=name.lower().replace(" ", "-"))


async def _web(method: str, address: str) -> Response:
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://127.0.0.1", headers=SCREENS
    ) as web:
        return await web.request(method, address)


async def _filed(tmp_path: Path, *targets: Any) -> tuple[uuid.UUID, Path, list[str]]:
    """A file linked to each target (a Project or Category), and the address of each link."""
    path = tmp_path / "letter.txt"
    path.write_text("a letter", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(tmp_path))
        db.add_all([root, *targets])
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(path),
            filename=path.name,
            ext=".txt",
            status=AssetStatus.LINKED,
        )
        db.add(asset)
        await db.flush()
        addresses = []
        for target in targets:
            kind = (
                LinkTargetType.PROJECT if isinstance(target, Project) else LinkTargetType.CATEGORY
            )
            db.add(
                AssetLink(
                    asset_id=asset.id,
                    target_type=kind,
                    target_id=target.id,
                    confidence=0.9,
                    source=LinkSource.DEEPSEEK,
                )
            )
            addresses.append(f"/api/assets/{asset.id}/link/{kind.value}/{target.id}")
        await db.commit()
        return asset.id, path, addresses


async def _asset(asset_id: uuid.UUID) -> Asset:
    async with AsyncSessionLocal() as db:
        return await db.get(Asset, asset_id)


async def _links() -> list[uuid.UUID]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(AssetLink.target_id))).all())


async def test_the_link_goes_the_file_stays_and_the_correction_is_kept(tmp_path: Path) -> None:
    project = _project("Wrong one")
    asset_id, path, (address,) = await _filed(tmp_path, project)

    answer = await _web("DELETE", address)

    assert answer.status_code == 200 and answer.json()["status"] == "INBOX"
    assert await _links() == []
    assert path.read_text(encoding="utf-8") == "a letter"
    assert (await _asset(asset_id)).full_path == str(path)
    async with AsyncSessionLocal() as db:
        (entry,) = (await db.scalars(select(AuditLog))).all()
    assert (entry.action_type, entry.reversible) == ("LINK_REMOVED", False)
    assert entry.details["target_id"] == str(project.id)
    assert (entry.details["made_by"], entry.details["confidence"]) == ("DEEPSEEK", 0.9)


async def test_a_file_with_another_link_stays_linked(tmp_path: Path) -> None:
    keep = Category(name="Kept")
    asset_id, _, (address, _) = await _filed(tmp_path, _project("Wrong one"), keep)

    await _web("DELETE", address)

    assert await _links() == [keep.id]
    assert (await _asset(asset_id)).status == AssetStatus.LINKED


async def test_a_link_that_is_not_there_is_refused(tmp_path: Path) -> None:
    asset_id, _, _ = await _filed(tmp_path, _project("Right one"))

    answer = await _web("DELETE", f"/api/assets/{asset_id}/link/PROJECT/{uuid.uuid4()}")

    assert answer.status_code == 404
    assert len(await _links()) == 1
    async with AsyncSessionLocal() as db:
        assert (await db.scalars(select(AuditLog))).all() == []


async def test_it_leaves_the_project_count_and_the_chat_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_vectors(*_: Any, **__: Any) -> tuple[str, list]:
        return "none", []

    monkeypatch.setattr(rag, "embed", no_vectors)
    project = _project("Wrong one")
    _, _, (address,) = await _filed(tmp_path, project)

    async def seen() -> tuple[int, list[str]]:
        async with AsyncSessionLocal() as db:
            report = await evaluate_system_health(db)
            sources, _ = await rag._retrieve_scoped_assets(
                db, question="letter", scope_type="PROJECT", scope_id=project.id, top_k=5
            )
        (row,) = report["projects"]
        return row["linked_assets"], [asset.filename for asset in sources]

    assert await seen() == (1, ["letter.txt"])
    await _web("DELETE", address)
    assert await seen() == (0, [])


@pytest.mark.parametrize("cut_off", [False, True])
async def test_an_undo_does_not_say_filed_when_no_link_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut_off: bool
) -> None:
    asset_id, path, (address,) = await _filed(tmp_path, _project("Wrong one"))
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        entry = await SafeExecutor.move_asset(db, asset, tmp_path / "out" / path.name)
    await _web("DELETE", address)

    if cut_off:  # the app closes right after the file is back, before the record says so
        start_again = _stop_at_move(monkeypatch, after=True)
        with pytest.raises(Stopped):
            await _undo(entry.id)
        start_again()
        assert await _settle() == 0
    else:
        await _undo(entry.id)

    asset = await _asset(asset_id)
    assert (asset.full_path, asset.status) == (str(path), AssetStatus.INBOX)


async def test_a_vanished_file_is_not_found_again_as_filed(tmp_path: Path) -> None:
    asset_id, _, (address,) = await _filed(tmp_path, _project("Wrong one"))
    async with AsyncSessionLocal() as db:
        mark_missing(await db.get(Asset, asset_id), datetime.now(UTC))
        await db.commit()

    await _web("DELETE", address)

    assert (await _asset(asset_id)).status_before_missing == AssetStatus.INBOX


async def test_the_last_file_takes_what_was_learned_with_it(tmp_path: Path) -> None:
    project = _project("Wrong one")
    project.centroid_embedding = [0.5] * 1024
    _, _, (address,) = await _filed(tmp_path, project)

    await _web("DELETE", address)

    async with AsyncSessionLocal() as db:
        assert (await db.get(Project, project.id)).centroid_embedding is None


async def _proposal(asset_id: uuid.UUID, target_id: uuid.UUID) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        proposal = ActionProposal(
            asset_id=asset_id,
            action_type=ProposalActionType.MOVE,
            payload={"target_type": "PROJECT", "target_id": str(target_id)},
            status=ProposalStatus.PROPOSED,
        )
        db.add(proposal)
        await db.commit()
        return proposal.id


async def test_a_waiting_move_into_the_removed_project_is_dropped(tmp_path: Path) -> None:
    wrong, other = _project("Wrong one"), _project("Other")
    asset_id, _, (address,) = await _filed(tmp_path, wrong)
    into_wrong = await _proposal(asset_id, wrong.id)
    into_other = await _proposal(asset_id, other.id)

    await _web("DELETE", address)

    async with AsyncSessionLocal() as db:
        assert (await db.get(ActionProposal, into_wrong)).status == ProposalStatus.REJECTED
        assert (await db.get(ActionProposal, into_other)).status == ProposalStatus.PROPOSED


async def test_an_answer_given_at_the_same_moment_is_not_written_over(tmp_path: Path) -> None:
    wrong = _project("Wrong one")
    asset_id, _, (address,) = await _filed(tmp_path, wrong)
    waiting = await _proposal(asset_id, wrong.id)
    url = settings.database_url.replace("+asyncpg", "")

    def approve_first(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("UPDATE action_proposals"):
            with psycopg.connect(url, autocommit=True) as other:
                other.execute(
                    "UPDATE action_proposals SET status = 'APPROVED' WHERE id = %s", (waiting,)
                )

    event.listen(engine.sync_engine, "before_cursor_execute", approve_first)
    try:
        await _web("DELETE", address)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", approve_first)

    async with AsyncSessionLocal() as db:
        assert (await db.get(ActionProposal, waiting)).status == ProposalStatus.APPROVED


async def test_the_project_is_learned_again_without_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    learned: list[uuid.UUID] = []

    async def learn(db: Any, project_id: uuid.UUID) -> bool:
        learned.append(project_id)
        return True

    monkeypatch.setattr(routes_ops, "recompute_project_centroid", learn)
    project = _project("Wrong one")
    _, _, (address,) = await _filed(tmp_path, project)

    await _web("DELETE", address)

    assert learned == [project.id]


@pytest.mark.parametrize("stays_local", [True, False])
async def test_the_list_names_each_link_and_says_which_keep_it_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stays_local: bool
) -> None:
    async def setting(db: Any, key: str) -> bool:
        return stays_local

    monkeypatch.setattr(routes_ops, "get_runtime_value", setting)
    health = Category(name="Health", is_sensitive=True)
    scans = Category(name="Scans", parent=health)
    project = _project("Roof")
    await _filed(tmp_path, project, scans)

    (row,) = (await _web("GET", "/api/assets")).json()

    assert sorted((link["name"], link["private"]) for link in row["links"]) == [
        ("Roof", False),
        ("Scans", stays_local),
    ]
