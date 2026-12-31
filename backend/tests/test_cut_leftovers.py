"""What a cut leaves half-written is removed at the next start, and nothing else is.

Each "stop" ends the work in the middle of writing, as closing the app or losing power would.
"""

from __future__ import annotations

import errno
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import Stopped
from test_vault_cloud_journal import (
    TEXT,
    _asset,
    _entries,
    _file,
    _seal,
    _settle,
    _unlocked,  # noqa: F401 - the unlocked vault fixture
)

from app.db.models_vault import VaultItem, VaultItemStatus
from app.db.session import AsyncSessionLocal
from app.modules.vault import routes
from app.services import executor
from app.services.executor import SafeExecutor, move_temp
from app.services.hashing import should_ignore


async def _move(asset_id: uuid.UUID, dest: Path) -> None:
    async with AsyncSessionLocal() as db:
        await SafeExecutor.move_asset(db, await db.get(executor.Asset, asset_id), dest)


def _other_drive(monkeypatch: pytest.MonkeyPatch, source: Path) -> None:
    """A rename from `source` fails as it does between drives, so the file is copied."""
    real = executor.rename_new

    def replace(src: Any, dst: Any) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "other drive")
        real(src, dst)

    monkeypatch.setattr(executor, "rename_new", replace)


def _stop_copying(monkeypatch: pytest.MonkeyPatch) -> None:
    def half(src: Any, dst: Any) -> None:
        Path(dst).write_bytes(Path(src).read_bytes()[:5])
        raise Stopped

    monkeypatch.setattr(shutil, "copy2", half)


async def _cut_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """A move to another drive cut in the middle. Returns the file, its destination, the half."""
    asset_id, source = await _file(tmp_path)
    dest = source.parent / "far" / source.name
    with monkeypatch.context() as cut:
        _other_drive(cut, source)
        _stop_copying(cut)
        with pytest.raises(Stopped):
            await _move(asset_id, dest)
    half = move_temp(source, dest)
    assert half.is_file()
    return source, dest, half


async def test_a_half_copied_move_is_removed_and_said_in_its_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, dest, half = await _cut_copy(tmp_path, monkeypatch)
    theirs = [dest.parent / f".{dest.name}.solid_tmp", dest.parent / "x.dec.tmp"]
    for path in theirs:
        path.write_text("a person's own file")

    assert await _settle() == 0

    assert not half.exists() and source.read_text(encoding="utf-8") == TEXT
    assert [p.read_text() for p in theirs] == ["a person's own file"] * 2
    (entry,) = await _entries()
    assert entry.action_type == "MOVE_NOT_DONE"
    assert entry.details["temp_removed"] == [str(half)]


async def test_a_half_copy_stays_while_it_is_the_only_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, half = await _cut_copy(tmp_path, monkeypatch)
    source.unlink()

    assert await _settle() == 1

    assert half.is_file()


async def test_a_half_copy_that_is_locked_keeps_the_entry_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, half = await _cut_copy(tmp_path, monkeypatch)
    real = Path.unlink

    def locked(self: Path, missing_ok: bool = False) -> None:
        if self == half:
            raise PermissionError("open in another program")
        real(self, missing_ok=missing_ok)

    with monkeypatch.context() as held:
        held.setattr(Path, "unlink", locked)
        assert await _settle() == 1
    assert half.is_file()
    assert (await _entries())[0].action_type == "MOVE_PENDING"

    assert await _settle() == 0
    assert not half.exists()


def _stop_decrypting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop after the first part of the file is written out."""
    real = AESGCM.decrypt
    calls = 0

    def decrypt(self: AESGCM, *args: Any) -> bytes:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise Stopped
        return real(self, *args)

    monkeypatch.setattr(AESGCM, "decrypt", decrypt)


async def _unseal(item_id: str, target: Path | None = None, overwrite: bool = False) -> dict:
    async with AsyncSessionLocal() as db:
        body = routes.UnsealRequest(
            target_path=str(target) if target else None, overwrite=overwrite
        )
        return await routes.unseal_vault_item(uuid.UUID(item_id), body, db)


async def _said_readable(item_id: str) -> bool:
    async with AsyncSessionLocal() as db:
        item = await db.get(VaultItem, uuid.UUID(item_id))
    return item.status == VaultItemStatus.RESTORED and item.last_decrypted_at is not None


async def test_a_cut_unseal_leaves_no_readable_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    item = (await _seal(asset_id))["vault_item_id"]
    theirs = path.with_name(f"{path.name}.dec.tmp")
    theirs.write_text("a person's own file")
    with monkeypatch.context() as cut:
        _stop_decrypting(cut)
        with pytest.raises(Stopped):
            await _unseal(item)
    (entry,) = [e for e in await _entries() if e.action_type == "VAULT_UNSEAL_PENDING"]
    part = Path(entry.details["temp_path"])
    assert TEXT in part.read_text(encoding="utf-8")  # readable, and beside the destination
    assert should_ignore(part, part.parent, [])  # even with an emptied ignore list

    assert await _settle() == 0

    assert not part.exists() and theirs.read_text() == "a person's own file"
    (done,) = [e for e in await _entries() if e.action_type == "VAULT_UNSEAL_NOT_DONE"]
    assert done.details["temp_removed"] == [str(part)]


async def test_an_unseal_is_written_down_once(tmp_path: Path) -> None:
    asset_id, path = await _file(tmp_path)
    item = (await _seal(asset_id))["vault_item_id"]

    written = (await _unseal(item))["restored_path"]

    assert Path(written).read_text(encoding="utf-8") == TEXT
    (entry,) = [e for e in await _entries() if e.action_type.startswith("VAULT_UNSEAL")]
    assert (entry.action_type, entry.dest_path) == ("VAULT_UNSEAL", written)
    assert not list(path.parent.glob("*.dec.tmp"))


async def test_a_cut_while_sealing_removes_the_half_written_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    real = AESGCM.encrypt
    calls = 0

    def encrypt(self: AESGCM, *args: Any) -> bytes:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise Stopped
        return real(self, *args)

    with monkeypatch.context() as cut:
        cut.setattr(AESGCM, "encrypt", encrypt)
        with pytest.raises(Stopped):
            await _seal(asset_id)
    (entry,) = await _entries()
    assert entry.action_type == "VAULT_SEAL_COPY_PENDING"
    part = Path(entry.details["temp_path"])
    assert part.is_file()

    assert await _settle() == 0

    assert not part.exists() and path.read_text(encoding="utf-8") == TEXT
    assert (await _asset(asset_id)).full_path == str(path)
    assert [e.action_type for e in await _entries()] == ["VAULT_SEAL_COPY_NOT_DONE"]


async def test_a_cut_restore_over_a_file_removes_its_half_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    item = (await _seal(asset_id))["vault_item_id"]
    path.write_text("a newer file in the way", encoding="utf-8")
    real = executor.rename_new

    def replace(src: Any, dst: Any) -> None:
        if Path(dst) == path and Path(src).suffix == ".txt":  # the restored file into its place
            raise OSError(errno.EXDEV, "other drive")
        real(src, dst)

    with monkeypatch.context() as cut:
        cut.setattr(executor, "rename_new", replace)
        _stop_copying(cut)
        with pytest.raises(Stopped):
            await _unseal(item, path, overwrite=True)
    (entry,) = [e for e in await _entries() if e.action_type == "VAULT_REPLACE_PENDING"]
    restored = Path(entry.details["restored_path"])
    half = move_temp(restored, path)
    assert half.is_file()
    assert await _said_readable(item)  # although putting it over the file never finished

    assert await _settle() == 0

    assert not half.exists() and restored.read_text(encoding="utf-8") == TEXT


async def test_an_unseal_cut_before_its_record_is_recorded_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _ = await _file(tmp_path)
    item = (await _seal(asset_id))["vault_item_id"]

    def stop(*args: object) -> None:
        raise Stopped

    with monkeypatch.context() as cut:
        cut.setattr(routes, "record_unseal", stop)
        with pytest.raises(Stopped):
            await _unseal(item)

    assert await _settle() == 0

    (entry,) = [e for e in await _entries() if e.action_type.startswith("VAULT_UNSEAL")]
    assert (entry.action_type, Path(entry.dest_path).read_text(encoding="utf-8")) == (
        "VAULT_UNSEAL",
        TEXT,
    )
    assert await _said_readable(item)


async def test_a_refused_unseal_and_seal_close_their_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _ = await _file(tmp_path)

    def refuse(**kwargs: object) -> None:
        raise routes.VaultError("no room")

    with monkeypatch.context() as full:
        full.setattr(routes, "seal_copy_on_disk", refuse)
        with pytest.raises(HTTPException):
            await _seal(asset_id)
    item = (await _seal(asset_id))["vault_item_id"]
    monkeypatch.setattr(routes.vault_session, "get_passphrase", lambda: "not the passphrase")
    with pytest.raises(HTTPException):
        await _unseal(item)

    assert [e.action_type for e in await _entries()] == [
        "VAULT_SEAL_COPY_NOT_DONE",
        "VAULT_SEAL",
        "VAULT_UNSEAL_NOT_DONE",
    ]
