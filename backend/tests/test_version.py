from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app import version
from app.main import app


def test_the_version_of_a_clone_and_of_an_installed_app(tmp_path: Path) -> None:
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pyproject.toml").write_text('[project]\nversion = "3.4.5"\n')
    assert version.running_version(tmp_path) == "3.4.5"
    (tmp_path / "installed.json").write_text(json.dumps({"version": "3.5.0+abc123"}))
    assert version.running_version(tmp_path) == "3.5.0"


def test_the_api_says_the_same() -> None:
    assert app.version == version.running_version()
    assert version.releases(version.NOTES.read_text(encoding="utf-8"))[0].version == app.version


@pytest.mark.parametrize(
    "text",
    [
        "- a line with no release\n",
        "2.0.0 (2026-01-01)\nnot a line\n",
        "2.0.0 (2026-01-01)\n- a\n2.1.0 (2026-02-01)\n- b\n",
        "2.0.0 (2026-01-01)\n- a\n2.0.0 (2026-02-01)\n- b\n",
    ],
)
def test_notes_that_cannot_be_read(text: str) -> None:
    with pytest.raises(ValueError):
        version.releases(text)


def _package(folder: Path, notes: str | None, *steps: str) -> Path:
    path = folder / "SolidEngine-2.2.0-full.nupkg"
    with zipfile.ZipFile(path, "w") as packed:
        packed.writestr("lib/app/backend/app/main.py", "")
        if notes is not None:
            packed.writestr("lib/app/backend/app/release_notes.txt", notes)
        for step in steps:
            packed.writestr(f"lib/app/backend/alembic/versions/{step}", "")
    return path


def _installed(folder: Path, *steps: str) -> Path:
    versions = folder / "backend" / "alembic" / "versions"
    versions.mkdir(parents=True)
    for step in steps:
        (versions / step).write_text("")
    return folder


def test_a_package_says_what_each_newer_release_is_about(tmp_path: Path) -> None:
    notes = "2.2.0 (2026-03-01)\n- c\n2.1.0 (2026-02-01)\n- b\n2.0.0 (2026-01-01)\n- a\n"
    package = _package(tmp_path, notes, "0001_a.py", "0002_b.py")
    about = version.about_package(package, "2.0.0", _installed(tmp_path / "app", "0001_a.py"))
    assert [(r.version, r.date, r.lines) for r in about.releases] == [
        ("2.2.0", "2026-03-01", ("c",)),
        ("2.1.0", "2026-02-01", ("b",)),
    ]
    assert about.database_changes


def test_a_package_with_the_same_database(tmp_path: Path) -> None:
    package = _package(tmp_path, "2.0.1 (2026-01-02)\n- a\n", "0001_a.py", "__init__.py")
    about = version.about_package(package, "2.0.0", _installed(tmp_path / "app", "0001_a.py"))
    assert not about.database_changes


@pytest.mark.parametrize("notes", [None, "not notes"])
def test_a_package_that_does_not_say(tmp_path: Path, notes: str | None) -> None:
    with pytest.raises(ValueError):
        version.about_package(_package(tmp_path, notes), "2.0.0", tmp_path)
    with pytest.raises(ValueError):
        version.about_package(tmp_path / "missing.nupkg", "2.0.0", tmp_path)
