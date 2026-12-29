"""An installed app keeps its user's things outside its program folder, or does not start."""

from __future__ import annotations

import json
import ntpath
import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from app import paths
from app.modules.backups import place
from app.services import storage_volumes

APP = Path(__file__).resolve().parents[1] / "app"


def installed(program: Path, note: str = '{"installed": true}') -> Path:
    program.mkdir(exist_ok=True)
    (program / paths.INSTALL_NOTE).write_text(note, encoding="utf-8")
    return program


@pytest.mark.parametrize("launcher", paths.CLONE_FILES)
def test_a_clone_keeps_everything_in_its_own_folder(tmp_path: Path, launcher: str) -> None:
    (tmp_path / launcher).write_text("", encoding="utf-8")

    assert paths.data_home(tmp_path, {"LOCALAPPDATA": str(tmp_path / "local")}) == tmp_path
    assert not (tmp_path / "local").exists()


def test_an_installed_app_keeps_its_data_under_the_users_app_data(tmp_path: Path) -> None:
    program, local = installed(tmp_path / "program"), tmp_path / "ڈیٹا folder"

    home = paths.data_home(program, {"LOCALAPPDATA": str(local)})

    assert home == local / "SolidEngineData" and home.is_dir()


@pytest.mark.parametrize("note", ["", "not json", "[]", "{}", '{"installed": "yes"}', None])
def test_a_damaged_note_stops_the_start(tmp_path: Path, note: str | None) -> None:
    program = installed(tmp_path / "program", note or "")
    if note is None:  # something that cannot be read as a file
        (program / paths.INSTALL_NOTE).unlink()
        (program / paths.INSTALL_NOTE).mkdir()

    with pytest.raises(SystemExit, match="installation is damaged"):
        paths.data_home(program, {"LOCALAPPDATA": str(tmp_path / "local")})
    assert not (tmp_path / "local").exists()


@pytest.mark.parametrize("environment", [{}, {"LOCALAPPDATA": ""}, {"LOCALAPPDATA": "relative"}])
def test_no_app_data_folder_stops_the_start(tmp_path: Path, environment: dict[str, str]) -> None:
    with pytest.raises(SystemExit, match="LOCALAPPDATA"):
        paths.data_home(installed(tmp_path / "program"), environment)


def test_a_data_folder_that_cannot_be_made_stops_the_start(tmp_path: Path) -> None:
    (tmp_path / "local").write_text("a file where the folder should be", encoding="utf-8")

    with pytest.raises(SystemExit, match="cannot be made"):
        paths.data_home(installed(tmp_path / "program"), {"LOCALAPPDATA": str(tmp_path / "local")})


def test_a_program_folder_without_note_or_launcher_stops_the_start(tmp_path: Path) -> None:
    """An installed app that lost its note must not take itself for a clone."""
    with pytest.raises(SystemExit, match="installation is damaged"):
        paths.data_home(tmp_path, {"LOCALAPPDATA": str(tmp_path / "local")})
    assert not (tmp_path / "local").exists()


def test_neither_the_apps_drive_nor_its_datas_is_suggested_for_backups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def volume(letter: str) -> SimpleNamespace:
        kind = SimpleNamespace(value="FIXED")
        return SimpleNamespace(
            mount_point=f"{letter}:\\", label=letter, kind=kind, total_bytes=10, used_bytes=1
        )

    monkeypatch.setattr(storage_volumes, "detect_local_volumes", lambda: [volume(c) for c in "CDE"])
    monkeypatch.setattr(place, "detect_cloud_sync_folders", lambda: [])
    monkeypatch.setattr(place.os.path, "splitdrive", ntpath.splitdrive)  # drives, on any system
    monkeypatch.setattr(place, "APP_ROOT", PureWindowsPath("c:\\Programs\\SolidEngine"))
    monkeypatch.setattr(place, "DATA_HOME", PureWindowsPath("D:\\Users\\me\\AppData"))

    assert [d["label"] for d in place.suggest_backup_places()["drives"]] == ["E"]


def run_copy(program: Path, code: str, local: Path | None) -> subprocess.CompletedProcess[str]:
    """Run the app's own code from a copy of it, as an installed app holds it."""
    environment = {k: v for k, v in os.environ.items() if k != "LOCALAPPDATA"}
    environment |= {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    if local:
        environment["LOCALAPPDATA"] = str(local)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=program / "backend",
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


@pytest.fixture
def program(tmp_path: Path) -> Path:
    folder = installed(tmp_path / "program folder")
    shutil.copytree(APP, folder / "backend" / "app", ignore=shutil.ignore_patterns("__pycache__"))
    return folder


def test_both_folders_are_the_apps_own_and_nothing_is_written_beside_the_program(
    program: Path, tmp_path: Path
) -> None:
    before = sorted(program.rglob("*"))
    code = (
        "import asyncio, json\n"
        "from app.services import folder_guard as guard\n"
        "from app.config import settings\n"
        "async def none(_): return None\n"
        "guard.get_backup_target = none\n"
        "places = asyncio.run(guard.protected_places(None))\n"
        "print(json.dumps([str(guard.PROGRAM_ROOT), str(guard.DATA_HOME), [str(p) for p in places],\n"
        "                  settings.gdrive_oauth_token_path, settings.models_dir]))\n"
    )

    done = run_copy(program, code, tmp_path / "local")

    assert done.returncode == 0, done.stderr
    root, home, places, token, models = json.loads(done.stdout.splitlines()[-1])
    assert Path(root) == program and Path(home) == tmp_path / "local" / "SolidEngineData"
    assert {program.resolve(), Path(home).resolve()} <= {Path(p) for p in places}
    assert Path(token).is_relative_to(home) and Path(models).is_relative_to(home)
    assert sorted(program.rglob("*")) == before


def test_an_installed_app_owns_the_folder_around_current(tmp_path: Path) -> None:
    install, home = tmp_path / "SolidEngine", tmp_path / "SolidEngineData"

    assert paths.program_root(install / "current", home) == install
    assert paths.program_root(install / "Current", home) == install
    assert paths.program_root(install / "program", home) == install / "program"
    # A clone in a folder that happens to be called current owns only itself.
    assert paths.program_root(install / "current", install / "current") == install / "current"


def test_the_start_is_refused_in_plain_words(program: Path) -> None:
    done = run_copy(program, "import app.config", None)

    assert done.returncode == 1
    assert done.stderr.strip().startswith("Solid Engine did not start")
    assert "Traceback" not in done.stderr


def test_an_installed_app_uses_the_database_it_ships_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import local_runtime as runtime

    monkeypatch.setattr(runtime, "BUNDLED_DIR", tmp_path / "bundled")
    monkeypatch.setattr(runtime, "RUNTIME_DIR", tmp_path / "data")
    # Without the shipped copy nothing is looked for, or downloaded to, in the program folder.
    assert runtime.pg_files_dir().is_relative_to(tmp_path / "data")
    shipped = tmp_path / "bundled" / "postgres" / runtime.PG_FILES_FOLDER
    shipped.mkdir(parents=True)
    assert runtime.pg_files_dir() == shipped
