"""Safety rule 4: a file that leaves a private folder goes on being private.

The record stayed with the open folder around it, so only its path said it was private. Once the
path changes, the record is given to the private folder it leaves.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_move_sets import _build, _root, _wanted

from app.api.routes_proposals import PRIVATE_FOLDER, _decide_cloud_send
from app.db.models import (
    ActionProposal,
    Asset,
    AssetStatus,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.modules.vault.routes import list_vault_candidates
from app.services import cloud_door, move_sets
from app.services.executor import SafeExecutor
from app.services.hashing import compute_sha256
from app.services.privacy import in_private_folder
from app.watcher.reconciler import reconcile_root


async def _nested(tmp_path: Path) -> tuple[uuid.UUID, uuid.UUID, Path]:
    """An open folder, a private one inside it, and a file there held by the open folder."""
    watched = (tmp_path / "watched").resolve()
    (watched / "inner").mkdir(parents=True)
    outer = await _root(watched, local_only=False)
    (watched / "inner" / "diary.txt").write_text("a quiet day in the garden", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, outer))
    private = await _root_named("inner", watched / "inner")
    return outer, private, watched


async def _root_named(name: str, folder: Path) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name=name, root_path=str(folder), local_only=True)
        db.add(root)
        await db.commit()
        return root.id


async def _kept(private: uuid.UUID, now_at: Path) -> None:
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset))).one()
        assert Path(asset.full_path) == now_at
        assert asset.root_id == private
        assert await in_private_folder(db, asset) is True


async def test_an_approved_move_and_its_undo(tmp_path: Path) -> None:
    outer, private, watched = await _nested(tmp_path)
    source, dest = watched / "inner" / "diary.txt", watched / "filed" / "diary.txt"
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset))).one()
        assert asset.root_id == outer
        entry = await SafeExecutor.move_asset(db, asset, dest)
        await db.commit()
    await _kept(private, dest)
    async with AsyncSessionLocal() as db:
        await SafeExecutor.rollback_audit_log(db, entry.id)
    await _kept(private, source)


async def test_a_move_set(tmp_path: Path) -> None:
    outer, private, watched = await _nested(tmp_path)
    dest = watched / "filed" / "diary.txt"
    await _wanted(outer, watched / "inner" / "diary.txt", dest)
    built = await _build()
    async with AsyncSessionLocal() as db:
        await move_sets.take_set(db, built.id, built.fingerprint, [built.lines[0].id])
    await move_sets.run_set(built.id)
    await _kept(private, dest)


async def test_a_move_by_hand(tmp_path: Path) -> None:
    outer, private, watched = await _nested(tmp_path)
    source, dest = watched / "inner" / "diary.txt", watched / "diary.txt"
    async with AsyncSessionLocal() as db:  # as after it was read: found again by its hash
        (await db.scalars(select(Asset))).one().sha256 = compute_sha256(source)
        await db.commit()
    source.rename(dest)
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, outer))
    await _kept(private, dest)


async def test_setting_it_aside(tmp_path: Path) -> None:
    _, private, _ = await _nested(tmp_path)
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset))).one()
        await SafeExecutor.quarantine_asset(db, asset)
        await db.commit()
        now_at = Path(asset.full_path)
    await _kept(private, now_at)


async def test_refusing_one_file_leaves_the_open_folders_sends(tmp_path: Path) -> None:
    outer, _, _ = await _nested(tmp_path)
    async with AsyncSessionLocal() as db:
        inside = (await db.scalars(select(Asset))).one()
        other = Asset(
            root_id=outer,
            full_path=str(tmp_path / "watched" / "other.txt"),
            filename="other.txt",
            status=AssetStatus.INDEXED,
        )
        db.add(other)
        await db.flush()
        waiting = [
            ActionProposal(
                asset_id=asset.id,
                action_type=ProposalActionType.CLOUD_SEND,
                status=ProposalStatus.PROPOSED,
                payload={},
            )
            for asset in (inside, inside, other)
        ]
        db.add_all(waiting)
        await db.commit()
        assert await _decide_cloud_send(db, waiting[0], True, False) == PRIVATE_FOLDER
        for proposal in waiting:
            await db.refresh(proposal)
        assert [p.status for p in waiting] == [
            ProposalStatus.REJECTED,
            ProposalStatus.REJECTED,
            ProposalStatus.PROPOSED,
        ]


async def test_the_vault_offers_it(tmp_path: Path) -> None:
    await _nested(tmp_path)
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset))).one()
        asset.status = AssetStatus.INDEXED
        await db.commit()
        offered = await list_vault_candidates(limit=10, db=db)
    assert [row["filename"] for row in offered] == ["diary.txt"]


async def test_a_name_with_no_file_behind_it_does_not_pass(tmp_path: Path) -> None:
    await _nested(tmp_path)
    try:
        await cloud_door.send(
            "claude",
            answer=cloud_door.GateAnswer(private=False),
            purpose="sorting",
            files=["diary.txt"],
            about=[],
            request={"model": "m", "max_tokens": 1, "messages": []},
        )
    except cloud_door.CloudRefused as refused:
        assert "which file" in str(refused)
    else:
        raise AssertionError("it was sent")
