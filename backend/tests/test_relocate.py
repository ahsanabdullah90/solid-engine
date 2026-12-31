"""Folder relocation after a drive letter change: only with the folder's own marker, after a dump."""

from __future__ import annotations

import uuid
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any

import pytest

from app.services import relocate, root_marker
from app.services.relocate import RelocateError


def test_drive_variants_keep_the_path_on_every_other_letter() -> None:
    variants = root_marker.drive_variants("C:\\Users\\me\\Photos", letters="CDE")
    # Read as Windows paths, so the check also holds where CI runs on Linux.
    assert [str(PureWindowsPath(v)) for v in variants] == [
        "D:\\Users\\me\\Photos",
        "E:\\Users\\me\\Photos",
    ]


def test_find_relocated_folder_returns_only_marked_folders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ours = tmp_path / "moved"
    other = tmp_path / "elsewhere"
    ours.mkdir()
    other.mkdir()
    rid = str(uuid.uuid4())
    monkeypatch.setattr(root_marker, "drive_variants", lambda old: [ours, other])
    root_marker.write_marker(ours, rid)
    assert root_marker.find_relocated_folder(rid, "C:\\Photos") == [str(ours)]


async def test_relocation_refused_without_the_folders_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(relocate, "check_marker", lambda folder, rid: "not_ours")
    root = SimpleNamespace(id=uuid.uuid4(), root_path="D:\\Photos")
    with pytest.raises(RelocateError, match="marker"):
        await relocate.relocate_root(object(), root, tmp_path)  # type: ignore[arg-type]
    assert root.root_path == "D:\\Photos"


async def test_relocation_updates_folder_and_files_after_a_dump(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(relocate, "check_marker", lambda folder, rid: "ok")
    monkeypatch.setattr(relocate, "backup_postgres_db", lambda d, keep_latest: {"status": "ok"})
    old = "D:\\Photos"
    new = str(tmp_path)
    root = SimpleNamespace(id=uuid.uuid4(), root_path=old)
    files = [
        SimpleNamespace(full_path=old + "\\a.jpg"),
        SimpleNamespace(full_path=old + "\\sub\\b.jpg"),
    ]

    class FakeDB:
        def __init__(self) -> None:
            self.added: list[Any] = []
            self.committed = False

        async def scalars(self, stmt: object) -> Any:
            if "watched_roots" in str(stmt):
                return []  # no private folder
            return SimpleNamespace(all=lambda: files)

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.committed = True

    db = FakeDB()
    result = await relocate.relocate_root(db, root, tmp_path)  # type: ignore[arg-type]

    assert root.root_path == new
    assert [f.full_path for f in files] == [new + "\\a.jpg", new + "\\sub\\b.jpg"]
    assert db.committed and result["files_updated"] == 2
    assert [o.action_type for o in db.added] == ["ROOT_RELOCATED"]


async def test_failed_dump_changes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(relocate, "check_marker", lambda folder, rid: "ok")
    monkeypatch.setattr(relocate, "backup_postgres_db", lambda d, keep_latest: {"status": "failed"})
    root = SimpleNamespace(id=uuid.uuid4(), root_path="D:\\Photos")
    with pytest.raises(RelocateError, match="dump"):
        await relocate.relocate_root(object(), root, tmp_path)  # type: ignore[arg-type]
    assert root.root_path == "D:\\Photos"
