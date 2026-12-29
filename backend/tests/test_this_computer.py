"""The name the app shows for the computer it runs on."""

from __future__ import annotations

from pathlib import Path

import pytest

from app import config
from app.config import Settings, computer_name, settings


@pytest.mark.parametrize(
    ("chosen", "own", "shown"),
    [
        ("Office PC", "DESKTOP-ABC", "Office PC"),
        ("  ", "DESKTOP-ABC.lan", "DESKTOP-ABC"),
        ("", "", "this computer"),
    ],
)
def test_the_chosen_name_comes_first_then_the_computers_own(
    chosen: str, own: str, shown: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "machine_name", chosen)
    monkeypatch.setattr(config.platform, "node", lambda: own)

    assert computer_name() == shown


def test_the_name_is_read_from_env(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("MACHINE_NAME=Home-PC\n", encoding="utf-8")

    assert Settings(_env_file=tmp_path / ".env").machine_name == "Home-PC"


def test_nothing_that_talks_to_the_cloud_reads_the_name() -> None:
    app = Path(config.__file__).resolve().parent
    users = [
        found.relative_to(app).as_posix()
        for found in app.rglob("*.py")
        if "computer_name" in found.read_text(encoding="utf-8")
    ]

    assert sorted(users) == ["api/routes.py", "config.py"]
