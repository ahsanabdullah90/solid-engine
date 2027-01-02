"""Watched folders: must exist, may not hold or sit inside the app, and the app ignores its own folders."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.api import routes
from app.config import REPO_ROOT, settings
from app.services.hashing import should_ignore


async def _no_backup(db: object) -> None:
    return None


@pytest.fixture
def no_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import folder_guard

    monkeypatch.setattr(folder_guard, "get_backup_target", _no_backup)


async def test_missing_folder_is_refused(no_backup: None, tmp_path: Path) -> None:
    with pytest.raises(HTTPException) as info:
        await routes._refuse_unsafe_folder(object(), tmp_path / "nope")  # type: ignore[arg-type]
    assert info.value.status_code == 422


async def test_app_folder_and_its_parent_are_refused(no_backup: None) -> None:
    for folder in (REPO_ROOT, REPO_ROOT.parent):
        with pytest.raises(HTTPException) as info:
            await routes._refuse_unsafe_folder(object(), folder)  # type: ignore[arg-type]
        assert info.value.status_code == 422


async def test_ordinary_folder_is_allowed(
    no_backup: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.services import folder_guard

    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models-elsewhere"))
    monkeypatch.setattr(folder_guard, "data_root", lambda: tmp_path / "db-elsewhere")
    folder = tmp_path / "Documents"
    folder.mkdir()
    await routes._refuse_unsafe_folder(object(), folder)  # type: ignore[arg-type]


async def test_startup_pauses_an_unsafe_folder_and_keeps_a_normal_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.services import folder_guard

    unsafe = SimpleNamespace(
        id=uuid.uuid4(), name="Bad", root_path=str(REPO_ROOT / "backend"), enabled=True
    )
    normal_folder = tmp_path / "Docs"
    normal_folder.mkdir()
    normal = SimpleNamespace(
        id=uuid.uuid4(), name="Docs", root_path=str(normal_folder), enabled=True
    )

    # A drive that is not plugged in: the folder stays on, unless it would share with the app.
    away = SimpleNamespace(
        id=uuid.uuid4(), name="Stick", root_path=str(tmp_path / "gone"), enabled=True
    )
    away_in_app = SimpleNamespace(
        id=uuid.uuid4(), name="Bad too", root_path=str(REPO_ROOT / "not-there"), enabled=True
    )

    class FakeDB:
        def __init__(self) -> None:
            self.commits = 0

        async def scalars(self, stmt: object) -> Any:
            return SimpleNamespace(all=lambda: [unsafe, normal, away, away_in_app])

        async def get(self, *args: object) -> None:  # no backup place is chosen
            return None

        async def commit(self) -> None:
            self.commits += 1

    incidents: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> None:
        incidents.append(kwargs)

    async def places(db: object) -> list[Path]:
        return [REPO_ROOT.resolve(), tmp_path / "unrelated"]

    monkeypatch.setattr(folder_guard, "protected_places", places)
    monkeypatch.setattr("app.services.incidents.record_incident", record)

    paused = await folder_guard.pause_unsafe_roots(FakeDB())  # type: ignore[arg-type]

    assert paused == [str(unsafe.id), str(away_in_app.id)]
    assert unsafe.enabled is False and normal.enabled is True and away.enabled is True
    assert [i["error_code"] for i in incidents] == ["ROOT_UNSAFE_PAUSED"] * 2


def test_app_folders_are_always_ignored_even_with_an_empty_list(tmp_path: Path) -> None:
    for name in (".solid_runtime", ".solid_models", ".solid_vault", "x.solid_tmp"):
        assert should_ignore(tmp_path / name / "a.txt", tmp_path, [])
    assert not should_ignore(tmp_path / "notes.txt", tmp_path, [])
