"""Where an installed app's add-ons go, and when one counts as installed."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app import addon_env, paths
from app.modules.system_check import addons


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An installed app: its data folder is not its program folder."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "DATA_HOME", home)
    monkeypatch.setattr(sys, "path", list(sys.path))  # what a test adds is taken back
    yield home
    for name in [name for name in sys.modules if name.startswith("addon_")]:
        if name != "addon_env":
            sys.modules.pop(name, None)


def put_module(key: str, name: str, text: str = "") -> None:
    (addon_env.site_packages(key) / f"{name}.py").write_text(text, encoding="utf-8")


def test_a_clone_keeps_installing_into_its_own_python(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []

    class Done:
        returncode = 0

    monkeypatch.setattr(addons.subprocess, "run", lambda cmd, **_: ran.append(cmd) or Done())

    assert not addon_env.used()
    addons._pip_install(["something"], addon="gpu")
    addon_env.finish("gpu", ["no_such_module"])  # nothing to check in a clone
    addon_env.add_to_path()

    assert ran[0][0] == sys.executable
    assert not (paths.DATA_HOME / "addons").exists()


def test_an_add_on_is_used_only_once_its_libraries_import(installed: Path) -> None:
    python = addon_env.begin("search")
    assert Path(python).is_file() and Path(python).is_relative_to(installed)
    put_module("search", "addon_made_up_part")

    addon_env.add_to_path()
    assert str(addon_env.site_packages("search")) not in sys.path  # half done

    with pytest.raises(RuntimeError, match="Press Install again"):
        addon_env.finish("search", ["addon_made_up_part", "addon_missing_part"])
    assert not addon_env.is_ready("search")

    addon_env.finish("search", ["addon_made_up_part"])
    assert addon_env.is_ready("search")
    assert str(addon_env.site_packages("search")) in sys.path

    addon_env.begin("search")  # installing again: not ready until it has imported again
    assert not addon_env.is_ready("search")
    assert (addon_env.site_packages("search") / "addon_made_up_part.py").is_file()


def test_a_process_already_running_finds_an_add_on_installed_since(installed: Path) -> None:
    addon_env.begin("search")
    put_module("search", "addon_installed_later", "HERE = True\n")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("addon_installed_later")

    # Another process installed it: this one only sees the note on disk.
    (addon_env.folder("search") / "ready").write_text("ready\n", encoding="utf-8")

    assert importlib.import_module("addon_installed_later").HERE


def test_an_environment_cut_off_while_it_was_made_is_made_again(installed: Path) -> None:
    addon_env.interpreter("gpu").parent.mkdir(parents=True)
    addon_env.interpreter("gpu").write_text("half", encoding="utf-8")

    addon_env.begin("gpu")

    assert (addon_env.site_packages("gpu") / "pip").is_dir()


def test_the_model_is_downloaded_only_after_the_packages_import(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    have: set[str] = set()

    def part(name: str, model: str = "") -> addons.Part:
        def install(*_: Any) -> None:
            order.append(name)
            have.add(name)

        return addons.Part(name, 0, lambda: name in have, install, model=model)

    monkeypatch.setattr(addons, "_parts", lambda _: [part("packages"), part("model", "scan")])
    monkeypatch.setattr(addons, "_check_room", lambda _: None)
    monkeypatch.setattr(addon_env, "finish", lambda *_: order.append("checked"))

    addons._install("gpu", lambda _: None)

    assert order == ["packages", "checked", "model", "checked"]
