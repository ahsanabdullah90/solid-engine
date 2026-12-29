from __future__ import annotations

import json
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
