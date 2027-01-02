"""Safety rule 4: a file inside a private folder is private, whatever its record says.

A record belongs to one watched folder. Where a private folder lies inside an open one, or a
file was moved into a private folder, that is the open one, so every way out looks at the path.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fresh_database import empty_tables
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.api.routes_proposals import PRIVATE_FOLDER, _decide_cloud_send
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    LinkSource,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal, engine
from app.modules.chat.rag import _load_privacy_facts
from app.modules.cloud_storage.routes_cloud import _upload_block_reason
from app.modules.sorting.nodes import load_context_node, privacy_gate_node
from app.modules.sorting.send_gate import _folder_now_private
from app.services import cloud_door
from app.services.privacy import (
    GateAnswer,
    any_must_stay,
    cloud_consent_block,
    folder_forms,
    in_private_folder,
    lies_in,
    private_targets,
    revoke_cloud_sends,
)
from app.services.root_removal import StillKeepsFiles, remove_watched_root
from app.watcher.reconciler import reconcile_root

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture(autouse=True)
async def empty_database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await empty_tables()
    yield
    await engine.dispose()


async def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[uuid.UUID, uuid.UUID]:
    """An open folder with a private one inside it; the open one is scanned first."""
    monkeypatch.setattr(settings, "anthropic_api_key", "made-up")
    inner = tmp_path / "docs" / "inner"
    inner.mkdir(parents=True)
    (inner / "diary.txt").write_text("a quiet day in the garden", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        outer = WatchedRoot(name="docs", root_path=str(tmp_path / "docs"), local_only=False)
        db.add(outer)
        await db.commit()
        await reconcile_root(db, outer)
        private = WatchedRoot(name="inner", root_path=str(inner), local_only=True)
        db.add(private)
        await db.commit()
        asset = (await db.scalars(select(Asset))).one()
        assert asset.root_id == outer.id  # the record stays with the open folder
        asset.status = AssetStatus.INDEXED
        asset.extracted_text_preview = "a quiet day in the garden"
        await db.commit()
        return asset.id, private.id


async def test_no_way_out_takes_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asset_id, _ = await _setup(tmp_path, monkeypatch)
    state = await load_context_node({"asset_id": str(asset_id)})
    assert state["root_local_only"] is True
    assert all(c.get("private") for c in state["candidates"])
    assert (await privacy_gate_node({**state, "asset_id": str(asset_id)}))["is_sensitive"] is True
    assert await _folder_now_private(str(asset_id)) is True
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        assert await in_private_folder(db, asset) is True
        _, kept = await _load_privacy_facts(db, [asset])
        assert asset.id in kept  # chat, kept chats
        assert await _upload_block_reason(db, asset) is not None


async def test_a_project_of_such_a_file_is_not_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _ = await _setup(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        project = Project(name="Garden", slug="garden")
        db.add(project)
        await db.flush()
        db.add(
            AssetLink(
                asset_id=asset_id,
                target_type=LinkTargetType.PROJECT,
                target_id=project.id,
                source=LinkSource.USER,
                confidence=1.0,
            )
        )
        await db.commit()
        assert project.id in await private_targets(db)


async def test_a_waiting_send_is_withdrawn_and_cannot_be_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, private_id = await _setup(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        asset.ext, asset.extracted_text_preview = ".jpg", ""
        await db.commit()
        assert await cloud_consent_block(db, asset) is True
        assert (await db.scalars(select(ActionProposal))).all() == []  # never even asked
        waiting = [
            ActionProposal(
                asset_id=asset_id,
                action_type=ProposalActionType.CLOUD_SEND,
                status=ProposalStatus.PROPOSED,
                payload={},
                reason="made up",
            )
            for _ in range(2)
        ]
        db.add_all(waiting)
        await db.commit()
        assert await _decide_cloud_send(db, waiting[0], True, False) == PRIVATE_FOLDER
        await db.refresh(waiting[1])
        assert waiting[0].status == ProposalStatus.REJECTED
        # Making the folder private withdraws what waits, whoever's record holds the file.
        waiting[1].status = ProposalStatus.APPROVED
        await db.commit()
        await revoke_cloud_sends(db, private_id)
        await db.commit()
        await db.refresh(waiting[1])
        assert waiting[1].status == ProposalStatus.REJECTED


async def test_the_private_folder_is_not_removed_from_under_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, private_id = await _setup(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        with pytest.raises(StillKeepsFiles):
            await remove_watched_root(db, await db.get(WatchedRoot, private_id))


async def test_the_cloud_door_asks_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that forgot the rule, and says the content may leave, is still stopped."""
    asset_id, _ = await _setup(tmp_path, monkeypatch)

    def no_client() -> None:
        raise AssertionError("nothing may be sent")

    monkeypatch.setattr(cloud_door, "_claude_client", no_client)
    for about in ([asset_id], [uuid.uuid4()]):  # also a file there is no record of
        with pytest.raises(cloud_door.CloudRefused):
            await cloud_door.send(
                "claude",
                answer=GateAnswer(private=False),
                purpose="sorting",
                files=["diary.txt"],
                about=about,
                request={
                    "model": settings.claude_model,
                    "max_tokens": 10,
                    "messages": [{"role": "user", "content": "a quiet day"}],
                },
            )


async def test_a_file_moved_into_a_private_folder(tmp_path: Path) -> None:
    (tmp_path / "open").mkdir()
    (tmp_path / "private").mkdir()
    async with AsyncSessionLocal() as db:
        outer = WatchedRoot(name="open", root_path=str(tmp_path / "open"), local_only=False)
        private = WatchedRoot(name="p", root_path=str(tmp_path / "private"), local_only=True)
        db.add_all([outer, private])
        await db.flush()
        moved = Asset(
            root_id=outer.id,  # an approved move changes the path, not the folder of the record
            full_path=str(tmp_path / "private" / "a.txt"),
            filename="a.txt",
            ext=".txt",
        )
        beside = Asset(  # "private2" is not inside "private"
            root_id=outer.id,
            full_path=str(tmp_path / "private2" / "b.txt"),
            filename="b.txt",
            ext=".txt",
        )
        db.add_all([moved, beside])
        await db.commit()
        assert await in_private_folder(db, moved) is True
        assert await any_must_stay(db, [moved.id]) is True
        assert await _upload_block_reason(db, moved) is not None
        assert await in_private_folder(db, beside) is False
        assert await any_must_stay(db, [beside.id]) is False


def test_paths_are_compared_by_whole_folder_names(tmp_path: Path) -> None:
    folder = tmp_path / "Private"
    folder.mkdir()
    assert lies_in(str(folder / "sub" / ".." / "a.txt"), folder_forms([folder])) is True
    assert lies_in(str(tmp_path / "Private2" / "a.txt"), folder_forms([folder])) is False
    assert lies_in("bad\0path", folder_forms([folder])) is True  # what cannot be compared stays
    link = tmp_path / "link"
    try:
        link.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("this computer does not allow making links")
    assert lies_in(str(link / "a.txt"), folder_forms([folder])) is True
    assert lies_in(str(folder / "a.txt"), folder_forms([link])) is True


async def test_the_private_folder_takes_its_records_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, private_id = await _setup(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, private_id))
        assert (await db.get(Asset, asset_id, populate_existing=True)).root_id == private_id
        outer = await db.scalar(select(WatchedRoot).where(WatchedRoot.local_only.is_(False)))
        await reconcile_root(db, outer)  # and the folder around it leaves them there
        assert (await db.get(Asset, asset_id, populate_existing=True)).root_id == private_id
