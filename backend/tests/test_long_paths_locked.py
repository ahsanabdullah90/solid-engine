"""Long paths, locked files and unreadable folders give clear results instead of silent skips."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.services import executor, hashing
from app.watcher.reconciler import _walk_root_files


def test_openable_path_uses_the_windows_long_form() -> None:
    path = Path("C:/Users/x/a.txt")
    out = hashing.openable_path(path)
    if os.name == "nt":
        assert str(out).startswith("\\\\?\\")
    else:
        assert out == path


def test_sha256_of_a_long_named_file(tmp_path: Path) -> None:
    deep = tmp_path
    for _ in range(6):
        deep = deep / ("a_long_folder_name_" * 5)
    hashing.openable_path(deep).mkdir(parents=True)  # the same long-path form the app uses
    f = deep / "file.txt"
    hashing.openable_path(f).write_bytes(b"content")
    assert hashing.compute_sha256(f) is not None


def test_locked_file_move_gives_a_clear_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "open.docx"
    src.write_bytes(b"data")
    dest = tmp_path / "sorted" / "open.docx"

    def locked(*args: object, **kwargs: object) -> None:
        raise PermissionError("file is open in another program")

    monkeypatch.setattr(executor.os, "replace", locked)
    monkeypatch.setattr(executor.shutil, "copy2", locked)

    with pytest.raises(executor.SafeExecutionError, match=r"Could not move 'open\.docx'"):
        executor._verified_move(src, dest)
    assert src.exists()  # the original is never removed on a failure


def test_unreadable_folder_is_reported_not_silently_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_walk(path: Path, onerror: object = None) -> object:
        if callable(onerror):
            onerror(PermissionError("access denied"))
        return iter(())

    monkeypatch.setattr(os, "walk", fake_walk)
    errors: list[OSError] = []
    found, _ = _walk_root_files(tmp_path, [], False, errors=errors)
    assert found == []
    assert len(errors) == 1 and isinstance(errors[0], PermissionError)
