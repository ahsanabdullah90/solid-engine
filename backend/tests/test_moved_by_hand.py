"""A file keeps its privacy when it is moved or copied by hand between watched folders."""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select
from test_cloud_outbound import database, needs_db  # noqa: F401

from app.api.routes_proposals import PRIVATE_COPY, _decide_cloud_send
from app.db.models import (
    ActionProposal,
    Asset,
    AssetStatus,
    AuditLog,
    DuplicateGroup,
    DuplicateMember,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_vault import VaultItem
from app.db.session import AsyncSessionLocal
from app.modules.chat import rag
from app.modules.cloud_storage.routes_cloud import _upload_block_reason
from app.services.intake_release import RELEASED
from app.services.privacy import any_must_stay, in_private_folder, note_copies_on_record
from app.services.root_removal import remove_watched_root
from app.watcher.reconciler import fill_sha256, reconcile_root, upsert_single_file

pytestmark = [needs_db, pytest.mark.usefixtures("database")]

WORDS = "Notes on the garden beds and what to plant there."


@pytest.fixture
async def db() -> AsyncIterator[object]:
    async with AsyncSessionLocal() as session:
        yield session


async def _folder(db, tmp_path: Path, name: str, **facts: object) -> WatchedRoot:
    (tmp_path / name).mkdir(parents=True)
    root = WatchedRoot(name=name, root_path=str(tmp_path / name), **({"local_only": False} | facts))
    db.add(root)
    await db.commit()
    await reconcile_root(db, root)  # writes the folder's marker
    return root


async def _listed(db, root: WatchedRoot, name: str, text: str = WORDS, sha: bool = True) -> Asset:
    path = Path(root.root_path) / name
    path.write_text(text)
    asset = await upsert_single_file(db, root, path)
    assert asset is not None
    if sha:
        await fill_sha256(asset)
        await db.commit()
    return asset


async def _records(db) -> list[Asset]:
    query = select(Asset).order_by(Asset.created_at).execution_options(populate_existing=True)
    return list(await db.scalars(query))


@pytest.mark.parametrize("kind", [{"local_only": True}, {"local_only": True, "is_intake": True}])
@pytest.mark.parametrize("old_first", [True, False])
@pytest.mark.parametrize("by", ["scan", "watcher"])
async def test_a_file_moved_out_of_a_private_folder_keeps_its_record_and_privacy(
    db, tmp_path: Path, kind: dict, old_first: bool, by: str
) -> None:
    private = await _folder(db, tmp_path, "Private", **kind)
    open_ = await _folder(db, tmp_path, "Open")
    asset = await _listed(db, private, "garden.txt")
    new = Path(open_.root_path) / "garden.txt"
    Path(asset.full_path).rename(new)

    if old_first:
        await reconcile_root(db, private)
    if by == "scan":
        await reconcile_root(db, open_)
    else:
        await upsert_single_file(db, open_, new)
    await reconcile_root(db, private)

    (found,) = await _records(db)
    assert (found.id, found.root_id, found.full_path) == (asset.id, private.id, str(new))
    assert found.status != AssetStatus.MISSING
    assert await in_private_folder(db, found) and await any_must_stay(db, [found.id])


async def test_a_move_between_open_folders_keeps_the_record_which_follows(
    db, tmp_path: Path
) -> None:
    first = await _folder(db, tmp_path, "First")
    second = await _folder(db, tmp_path, "Second")
    asset = await _listed(db, first, "garden.txt")
    first.enabled = False  # a paused folder is looked in too
    await db.commit()
    Path(asset.full_path).rename(Path(second.root_path) / "garden.txt")

    await reconcile_root(db, second)

    (found,) = await _records(db)
    assert (found.id, found.root_id) == (asset.id, second.id)
    assert not await in_private_folder(db, found)


@pytest.mark.parametrize("sha", [True, False])
async def test_a_copy_of_a_private_file_stays_here(db, tmp_path: Path, sha: bool) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    original = await _listed(db, private, "garden.txt", sha=sha)
    copy = await _listed(db, open_, "other name.txt")

    assert copy.id != original.id and copy.root_id == open_.id
    assert await in_private_folder(db, copy)
    assert await any_must_stay(db, [copy.id])
    assert "a copy of a private file" in str(await _upload_block_reason(db, copy))
    assert copy.id in (await rag._load_privacy_facts(db, [copy]))[1]


async def test_a_copy_listed_before_its_private_original_stays_here(db, tmp_path: Path) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    copy = await _listed(db, open_, "garden.txt")
    assert not await any_must_stay(db, [copy.id])

    await _listed(db, private, "garden.txt")

    assert await in_private_folder(db, copy) and await any_must_stay(db, [copy.id])


@pytest.mark.parametrize("why", ["quarantined", "missing", "private words"])
async def test_a_private_record_counts_in_any_state(db, tmp_path: Path, why: str) -> None:
    held = await _folder(db, tmp_path, "Held", local_only=why != "private words")
    open_ = await _folder(db, tmp_path, "Open")
    name = "passport scan.txt" if why == "private words" else "garden.txt"
    original = await _listed(db, held, name)
    if why != "private words":
        original.status = AssetStatus[why.upper()]
        await db.commit()

    copy = await _listed(db, open_, "copy.txt")

    assert await in_private_folder(db, copy)


@pytest.mark.parametrize("gone", ["folder", "marker"])
async def test_a_drive_that_cannot_be_reached_has_lost_no_file(
    db, tmp_path: Path, gone: str
) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    original = await _listed(db, private, "garden.txt")
    shutil.copy2(original.full_path, Path(open_.root_path) / "garden.txt")
    if gone == "folder":
        Path(private.root_path).rename(tmp_path / "unplugged")
    else:
        Path(original.full_path).rename(tmp_path / "elsewhere.txt")
        for entry in Path(private.root_path).iterdir():
            entry.rename(tmp_path / f"was {entry.name}")

    await reconcile_root(db, open_)

    old, new = await _records(db)
    assert (old.id, old.root_id, old.full_path) == (original.id, private.id, original.full_path)
    assert await in_private_folder(db, new)


async def test_a_released_file_stays_released_and_its_copies_stay_here(db, tmp_path: Path) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    released = await _listed(db, open_, "released.txt")
    db.add(AuditLog(action_type=RELEASED, details={"asset_id": str(released.id)}))
    await db.commit()
    await _listed(db, private, "garden.txt")
    copy = await _listed(db, open_, "copy.txt")

    assert not await in_private_folder(db, released)
    assert not await any_must_stay(db, [released.id])
    assert await in_private_folder(db, copy)


async def test_open_twins_and_empty_files_are_not_held(db, tmp_path: Path) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    first = await _listed(db, open_, "first.txt")
    second = await _listed(db, open_, "second.txt")
    await _listed(db, private, "empty.txt", text="")
    empty = await _listed(db, open_, "empty.txt", text="")

    for asset in (first, second, empty):
        assert not await in_private_folder(db, asset)
    assert not await any_must_stay(db, [first.id, second.id, empty.id])


async def test_a_copy_of_a_sealed_file_stays_here(db, tmp_path: Path) -> None:
    first = await _folder(db, tmp_path, "First")
    original = await _listed(db, first, "garden.txt")
    original.status = AssetStatus.ARCHIVED
    db.add(
        VaultItem(
            asset_id=original.id,
            original_path=original.full_path,
            vault_path=str(tmp_path / "sealed"),
            original_filename=original.filename,
            original_size_bytes=original.size_bytes,
            encrypted_size_bytes=original.size_bytes,
            plaintext_sha256=original.sha256,
            ciphertext_sha256="0" * 64,
        )
    )
    await db.commit()

    copy = await _listed(db, first, "copy.txt")

    assert await in_private_folder(db, copy)


async def test_a_waiting_send_of_a_copy_is_refused_and_says_why(db, tmp_path: Path) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    await _listed(db, private, "garden.txt")
    copy = await _listed(db, open_, "copy.txt")
    waiting = ActionProposal(
        asset_id=copy.id,
        action_type=ProposalActionType.CLOUD_SEND,
        status=ProposalStatus.PROPOSED,
        payload={},
    )
    db.add(waiting)
    await db.commit()

    assert await _decide_cloud_send(db, waiting, True, False) == PRIVATE_COPY
    assert waiting.status == ProposalStatus.REJECTED
    assert open_.local_only is False


@pytest.mark.parametrize("kind", [{"local_only": True}, {"local_only": True, "is_intake": True}])
async def test_a_moved_file_that_was_not_matched_still_holds_the_new_one(
    db, tmp_path: Path, kind: dict
) -> None:
    private = await _folder(db, tmp_path, "Private", **kind)
    open_ = await _folder(db, tmp_path, "Open")
    original = await _listed(db, private, "garden.txt", sha=False)  # no SHA-256 to match on
    new_path = Path(open_.root_path) / "garden.txt"
    Path(original.full_path).rename(new_path)

    await reconcile_root(db, private)
    await reconcile_root(db, open_)

    old, new = await _records(db)
    assert (old.id, old.status) == (original.id, AssetStatus.MISSING)
    assert new.root_id == open_.id
    assert await in_private_folder(db, new) and await any_must_stay(db, [new.id])


async def _edit(db, root: WatchedRoot, asset: Asset, words: str) -> Asset:
    Path(asset.full_path).write_text(words)
    await reconcile_root(db, root)
    found = await db.scalar(
        select(Asset).where(Asset.id == asset.id).execution_options(populate_existing=True)
    )
    assert found is not None
    return found


@pytest.mark.parametrize("private_first", [True, False])
@pytest.mark.parametrize("gone", ["nothing", "record", "folder"])
async def test_a_copy_stays_held_after_it_is_changed(
    db, tmp_path: Path, private_first: bool, gone: str
) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    if private_first:
        original = await _listed(db, private, "garden.txt")
        copy = await _listed(db, open_, "copy.txt")
    else:
        copy = await _listed(db, open_, "copy.txt")
        original = await _listed(db, private, "garden.txt")
    if gone == "record":
        await db.execute(delete(DuplicateMember))
        await db.execute(delete(DuplicateGroup))
        await db.delete(original)
        await db.commit()
    elif gone == "folder":
        await remove_watched_root(db, private)

    changed = await _edit(db, open_, copy, WORDS + " And one line more.")

    assert changed.root_id == open_.id  # it stays where it belongs, and is held all the same
    assert await in_private_folder(db, changed)
    assert await any_must_stay(db, [changed.id])


async def test_a_copy_already_on_record_is_noted_once(db, tmp_path: Path) -> None:
    private = await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    await _listed(db, private, "garden.txt")
    copy = await _listed(db, open_, "copy.txt")
    await db.execute(delete(AuditLog))  # as an earlier version left it: nothing written down
    await db.commit()

    await note_copies_on_record(db)
    await note_copies_on_record(db)

    assert await db.scalar(select(func.count()).select_from(AuditLog)) == 1
    changed = await _edit(db, open_, copy, "other words altogether")
    assert await in_private_folder(db, changed)


async def test_an_open_file_that_was_edited_stays_open(db, tmp_path: Path) -> None:
    await _folder(db, tmp_path, "Private", local_only=True)
    open_ = await _folder(db, tmp_path, "Open")
    first = await _listed(db, open_, "first.txt")
    await _listed(db, open_, "second.txt")

    changed = await _edit(db, open_, first, "new words")

    assert not await in_private_folder(db, changed)
