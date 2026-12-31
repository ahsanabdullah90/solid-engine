"""A move to another drive keeps the original until the copy is saved and still the same, and no
rename ever lands on a name that was just taken."""

from __future__ import annotations

import errno
import os
import shutil
import stat
from pathlib import Path
from typing import Any

import pytest

from app.services import executor
from app.services.executor import SafeExecutionError


def _other_drive(monkeypatch: pytest.MonkeyPatch, src: Path) -> None:
    real = executor.rename_new

    def rename(a: Any, b: Any) -> None:
        if Path(a) == src:
            raise OSError(errno.EXDEV, "different drive")
        real(a, b)

    monkeypatch.setattr(executor, "rename_new", rename)


def _left_over(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*") if p.is_file())


def test_a_file_saved_again_while_it_is_copied_is_not_moved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "letter.txt"
    src.write_bytes(b"first")
    _other_drive(monkeypatch, src)
    real = shutil.copy2

    def copy_then_the_owner_saves(a: Any, b: Any) -> None:
        real(a, b)
        src.write_bytes(b"second, saved meanwhile")

    monkeypatch.setattr(executor.shutil, "copy2", copy_then_the_owner_saves)

    with pytest.raises(SafeExecutionError, match="changed while it was copied"):
        executor._verified_move(src, tmp_path / "other" / "letter.txt")

    assert src.read_bytes() == b"second, saved meanwhile"
    assert _left_over(tmp_path) == ["letter.txt"]  # our copy of the old content is taken back


def test_a_drive_that_cannot_confirm_the_copy_keeps_the_original(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "letter.txt"
    src.write_bytes(b"words")
    _other_drive(monkeypatch, src)

    def cannot(_: int) -> None:
        raise OSError(errno.EINVAL, "not supported")

    monkeypatch.setattr(executor.os, "fsync", cannot)

    with pytest.raises(SafeExecutionError, match="could not confirm"):
        executor._verified_move(src, tmp_path / "other" / "letter.txt")

    assert _left_over(tmp_path) == ["letter.txt"] and src.read_bytes() == b"words"


def test_a_read_only_file_moves_to_another_drive_and_stays_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "locked.txt"
    src.write_bytes(b"words")
    os.chmod(src, stat.S_IREAD)
    _other_drive(monkeypatch, src)
    dest = tmp_path / "other" / "locked.txt"

    executor._verified_move(src, dest)

    assert dest.read_bytes() == b"words" and not src.exists()
    assert not dest.stat().st_mode & stat.S_IWRITE


@pytest.mark.parametrize("cross_drive", [False, True])
def test_a_name_taken_a_moment_before_the_move_is_not_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cross_drive: bool
) -> None:
    src = tmp_path / "a.txt"
    src.write_bytes(b"mine")
    dest = tmp_path / "other" / "a.txt"
    if cross_drive:
        _other_drive(monkeypatch, src)
    monkeypatch.setattr(executor, "_exists", lambda _: False)  # the look was just before
    dest.parent.mkdir()
    dest.write_bytes(b"theirs")

    with pytest.raises(SafeExecutionError, match="already exists"):
        executor._verified_move(src, dest, known=executor.compute_sha256(src))

    assert src.read_bytes() == b"mine" and dest.read_bytes() == b"theirs"
    assert len(_left_over(tmp_path)) == 2


def test_rename_refuses_a_taken_name_where_there_are_no_hard_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src, taken, free = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    src.write_bytes(b"a")
    taken.write_bytes(b"b")

    def no_links(*_: Any, **__: Any) -> None:
        raise OSError(errno.EPERM, "not permitted")

    monkeypatch.setattr(executor.os, "link", no_links, raising=False)
    with pytest.raises(FileExistsError):
        executor.rename_new(src, taken)
    assert taken.read_bytes() == b"b"
    executor.rename_new(src, free)
    assert free.read_bytes() == b"a" and not src.exists()


def test_an_original_that_cannot_be_read_again_leaves_both_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "letter.txt"
    src.write_bytes(b"words")
    dest = tmp_path / "other" / "letter.txt"
    _other_drive(monkeypatch, src)
    real_copy, real_hash, failing = shutil.copy2, executor.compute_sha256, []

    def copy_then_the_disk_fails(a: Any, b: Any) -> None:
        real_copy(a, b)
        failing.append(src)

    monkeypatch.setattr(executor.shutil, "copy2", copy_then_the_disk_fails)
    monkeypatch.setattr(
        executor,
        "compute_sha256",
        lambda path: None if failing and Path(path) == src else real_hash(path),  # OSError: None
    )

    with pytest.raises(SafeExecutionError, match="could not be read a second time"):
        executor._verified_move(src, dest, known=real_hash(src))

    assert src.read_bytes() == b"words" and dest.read_bytes() == b"words"


def _as_windows_removes(monkeypatch: pytest.MonkeyPatch, held: Path | None = None) -> None:
    """A read-only file cannot be removed there; `held` cannot be removed at all."""
    real = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.exists() and (self == held or not self.stat().st_mode & stat.S_IWRITE):
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)


@pytest.mark.parametrize("held", [False, True])
def test_a_read_only_file_where_windows_refuses_to_remove_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, held: bool
) -> None:
    src = tmp_path / "locked.txt"
    src.write_bytes(b"words")
    os.chmod(src, stat.S_IREAD)
    _other_drive(monkeypatch, src)
    _as_windows_removes(monkeypatch, src if held else None)
    monkeypatch.setattr(executor.time, "sleep", lambda _: None)
    dest = tmp_path / "other" / "locked.txt"

    if held:  # it stays as it was, still read-only, and no copy is left behind
        with pytest.raises(SafeExecutionError):
            executor._verified_move(src, dest)
        assert src.read_bytes() == b"words" and not dest.exists()
        assert not src.stat().st_mode & stat.S_IWRITE
    else:
        executor._verified_move(src, dest)
        assert dest.read_bytes() == b"words" and not src.exists()
        assert not dest.stat().st_mode & stat.S_IWRITE
