"""Very long names, in Urdu and other scripts, can be quarantined, moved, sealed and put back.

A file name holds 255 bytes, and every letter here takes two to four. Names the app makes longer
(a prefix, a number, a temporary ending) are cut; the file gets its full name back afterwards.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_mover_properties import _other_drive, put_in_the_way, watched_folder

from app.db.models import WatchedRoot
from app.modules.cloud_storage.cloud_reconciliation import check_offload, move_offloaded
from app.modules.vault.personal_vault import (
    seal_copy_on_disk,
    set_original_aside,
    unseal_path_on_disk,
)
from app.services import executor
from app.services.executor import MoveConflictPolicy, SafeExecutor, fit_name, temp_name
from app.services.ingestion import save_dropped_file

many = settings(max_examples=30, deadline=None)


def _trimmed(text: str, ext: str) -> str:
    """As much of the text as fits in one file name with its extension."""
    stem = text.encode()[: 255 - len(ext.encode())].decode(errors="ignore")
    return stem + ext


long_names = st.builds(
    _trimmed,
    st.text("اردو字𐍈a", min_size=60, max_size=200).map(lambda t: "f" + t),  # noqa: RUF001
    st.sampled_from(["", ".txt", ".pdf"]),
)
LONGEST = _trimmed("فائل" * 100, ".txt")  # 254 or 255 bytes


def _fits(path: str | Path) -> bool:
    return len(Path(path).name.encode()) <= 255


@many
@given(name=long_names)
def test_a_long_name_is_quarantined_and_gets_its_full_name_back(name: str) -> None:
    with watched_folder(name, b"data") as (_folder, asset, db):
        source = Path(asset.full_path)

        log = asyncio.run(SafeExecutor.quarantine_asset(db, asset))

        held = Path(asset.full_path)
        assert _fits(held) and held.name.startswith(f"{asset.id}_")
        assert held.suffix == source.suffix and held.read_bytes() == b"data"
        assert log.source_path == str(source) and asset.filename == name

        asyncio.run(SafeExecutor.rollback_audit_log(db, log.id))
        assert asset.full_path == str(source) and asset.filename == name
        assert source.read_bytes() == b"data"


@many
@given(name=long_names, policy=st.sampled_from(list(MoveConflictPolicy)))
def test_a_long_name_moves_when_the_name_is_taken(name: str, policy: MoveConflictPolicy) -> None:
    with watched_folder(name, b"new") as (folder, asset, db):
        dest = folder / "out" / name
        put_in_the_way(dest, [b"old"])

        asyncio.run(SafeExecutor.move_asset(db, asset, dest, conflict_policy=policy))

        kept = sorted(p.read_bytes() for p in folder.rglob("*") if p.is_file())
        assert kept == [b"new", b"old"] and _fits(asset.full_path)
        if policy == MoveConflictPolicy.SKIP:
            assert Path(asset.full_path).name == name


@many
@given(name=long_names)
def test_a_long_name_moves_to_another_drive(name: str) -> None:
    with watched_folder(name, b"data") as (folder, asset, db):
        dest = folder / "out" / name

        with mock.patch.object(executor, "rename_new", _other_drive(Path(asset.full_path))):
            asyncio.run(SafeExecutor.move_asset(db, asset, dest))

        assert asset.full_path == str(dest) and dest.read_bytes() == b"data"


def _offload_steps(local_path, root_path, expected_remote_md5, expected_remote_sha256):
    """The two steps the Offload button takes: check, then move."""
    plan = check_offload(local_path, root_path, expected_remote_md5, expected_remote_sha256)
    move_offloaded(plan)
    return plan


def _seal_steps(source_path, root_path, backend="AES_256_GCM", passphrase=None):
    """The two steps the vault takes: make and check the sealed copy, then set the original aside."""
    result = seal_copy_on_disk(source_path, root_path, backend, passphrase)
    aside = Path(result["quarantined_original_path"])
    set_original_aside(source_path, aside, result["plaintext_sha256"])
    return result


def test_a_long_name_is_offloaded(tmp_path: Path) -> None:
    source = tmp_path / LONGEST
    source.write_bytes(b"data")

    result = _offload_steps(
        local_path=source,
        root_path=tmp_path,
        expected_remote_md5=hashlib.md5(b"data").hexdigest(),
        expected_remote_sha256=None,
    )

    held = Path(result["quarantine_path"])
    assert _fits(held) and held.suffix == ".txt" and held.read_bytes() == b"data"


def test_a_long_name_is_sealed_and_opened_again(tmp_path: Path) -> None:
    source = tmp_path / LONGEST
    source.write_bytes(b"secret")

    sealed = _seal_steps(source, tmp_path, passphrase="correct horse battery")
    assert _fits(sealed["quarantined_original_path"])

    def open_again(**extra: bool) -> Path:
        opened = unseal_path_on_disk(
            Path(sealed["vault_path"]), source, passphrase="correct horse battery", **extra
        )
        return Path(opened["restored_path"])

    assert open_again() == source and source.read_bytes() == b"secret"

    source.write_bytes(b"changed since")
    beside = open_again()  # the name is taken: a numbered one, never over the file there
    assert beside != source and _fits(beside) and beside.read_bytes() == b"secret"

    assert open_again(overwrite=True) == source and source.read_bytes() == b"secret"


def test_cut_temporary_names_never_collide() -> None:
    # Two long names that only differ past the cut, and the same name twice: the app and the worker
    # may copy them at the same moment.
    first, second = "a" * 250 + "1.txt", "a" * 250 + "2.txt"
    cut = {temp_name(n, ".solid_tmp", before=".") for n in (first, first, second)}

    assert len(cut) == 3
    assert all(len(n.encode()) <= 255 and n.endswith(".solid_tmp") for n in cut)
    assert temp_name("a.txt", ".solid_tmp", before=".") == ".a.txt.solid_tmp"
    assert len(temp_name(first, ".dec.tmp").encode()) <= 255


def test_a_cut_name_does_not_end_in_a_space_or_dot() -> None:
    # Windows drops them, so the name on disk would differ from the recorded one.
    assert fit_name("a" * 253 + " . more") == "a" * 253
    assert fit_name("a" * 250 + " .", ".txt") == "a" * 250 + " .txt"  # an extension follows


def test_a_name_with_undecodable_bytes_can_be_measured() -> None:
    assert fit_name("report", ".\udcff") == "report.\udcff"


@pytest.mark.skipif(os.name == "nt", reason="Windows file names are always text")
def test_a_file_with_an_undecodable_extension_is_still_quarantined() -> None:
    with watched_folder("report.\udcff", b"data") as (_folder, asset, db):
        asyncio.run(SafeExecutor.quarantine_asset(db, asset))

        assert Path(asset.full_path).read_bytes() == b"data"


def test_a_dropped_file_with_a_long_name_keeps_its_extension(tmp_path: Path) -> None:
    root = WatchedRoot(id=uuid.uuid4(), root_path=str(tmp_path), enabled=True)

    async def chunks() -> AsyncIterator[bytes]:
        yield b"data"

    name = "فائل" * 100 + ".pdf"
    first = asyncio.run(save_dropped_file(root, name, chunks()))
    second = asyncio.run(save_dropped_file(root, name, chunks()))  # the name is taken

    assert first != second and all(_fits(p) and p.suffix == ".pdf" for p in (first, second))
    assert first.read_bytes() == second.read_bytes() == b"data"
    assert not list(tmp_path.glob("*.solid_tmp"))
