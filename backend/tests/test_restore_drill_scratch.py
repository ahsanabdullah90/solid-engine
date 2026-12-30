"""The restore drill's own copies are removed, also under long paths. No database needed."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.modules.backups import drill
from app.services import hashing


def test_long_and_read_only_copies_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drill, "data_root", lambda: tmp_path)
    deep = drill.scratch_root()
    for _ in range(4):
        deep = deep / ("a_long_folder_name_" * 5)
    hashing.openable_path(deep, always=True).mkdir(parents=True)
    copy = deep / "restored.txt"
    assert len(str(copy)) > 260
    hashing.openable_path(copy).write_bytes(b"private words")
    os.chmod(hashing.openable_path(copy), stat.S_IREAD)

    assert drill.clear_scratch() is True
    assert list(drill.scratch_root().iterdir()) == []


def test_a_copy_that_cannot_be_removed_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drill, "data_root", lambda: tmp_path)
    drill.scratch_root().mkdir()
    (drill.scratch_root() / "0.txt").write_bytes(b"held open")

    def held(path: str) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(drill.os, "unlink", held)

    assert drill.clear_scratch() is False
    report = drill._left_behind({"could_not": "x"}, False)
    assert "could not be removed" in report["left_over"]
