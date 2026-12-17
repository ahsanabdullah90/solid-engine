"""Watched folders: must exist, may not hold or sit inside the app, and the app ignores its own folders."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api import routes
from app.config import REPO_ROOT, settings
from app.services import backup_runner
from app.services.hashing import should_ignore


async def _no_backup(db: object) -> None:
    return None


async def test_missing_folder_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(backup_runner, "get_backup_target", _no_backup)
    with pytest.raises(HTTPException) as info:
        await routes._refuse_unsafe_folder(object(), tmp_path / "nope")  # type: ignore[arg-type]
    assert info.value.status_code == 422


async def test_app_folder_and_its_parent_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_runner, "get_backup_target", _no_backup)
    for folder in (REPO_ROOT, REPO_ROOT.parent):
        with pytest.raises(HTTPException) as info:
            await routes._refuse_unsafe_folder(object(), folder)  # type: ignore[arg-type]
        assert info.value.status_code == 422


async def test_ordinary_folder_is_allowed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(backup_runner, "get_backup_target", _no_backup)
    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models-elsewhere"))
    from app.services import local_runtime

    monkeypatch.setattr(local_runtime, "data_root", lambda: tmp_path / "db-elsewhere")
    folder = tmp_path / "Documents"
    folder.mkdir()
    await routes._refuse_unsafe_folder(object(), folder)  # type: ignore[arg-type]


def test_app_folders_are_always_ignored_even_with_an_empty_list(tmp_path: Path) -> None:
    for name in (".solid_runtime", ".solid_models", ".solid_vault", "x.solid_tmp"):
        assert should_ignore(tmp_path / name / "a.txt", tmp_path, [])
    assert not should_ignore(tmp_path / "notes.txt", tmp_path, [])
