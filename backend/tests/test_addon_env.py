"""Where an installed app's add-ons go, and when one counts as installed."""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app import addon_env, paths
from app.modules.system_check import addons
from app.services import embeddings, model_store, transcription


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An installed app: its data folder is not its program folder."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "DATA_HOME", home)
    # What a test adds is taken back.
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    yield home
    for name in [name for name in sys.modules if name.startswith("addon_")]:
        if name != "addon_env":
            sys.modules.pop(name, None)


def put_module(key: str, name: str, text: str = "") -> None:
    (addon_env.site_packages(key) / f"{name}.py").write_text(text, encoding="utf-8")


def on_path(key: str) -> bool:
    return str(addon_env.site_packages(key)) in sys.path


def test_a_clone_keeps_installing_into_its_own_python(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []

    class Done:
        returncode = 0

    monkeypatch.setattr(addons.subprocess, "run", lambda cmd, **_: ran.append(cmd) or Done())
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    finders = list(sys.meta_path)

    assert not addon_env.used()
    addons._pip_install(["something"], addon="gpu")
    addon_env.finish("gpu", {"gpu": ["no_such_module"]})  # nothing to check in a clone
    addon_env.start()

    assert ran[0][0] == sys.executable
    assert sys.meta_path == finders
    assert not (paths.DATA_HOME / "addons").exists()


def test_an_add_on_is_used_only_once_its_libraries_import(installed: Path) -> None:
    python = addon_env.begin("search")
    assert Path(python).is_file() and Path(python).is_relative_to(installed)
    put_module("search", "addon_made_up_part")

    addon_env.add_to_path()
    assert not on_path("search")  # half done

    with pytest.raises(RuntimeError, match="Press Install again"):
        addon_env.finish("search", {"search": ["addon_made_up_part", "addon_missing_part"]})
    assert not addon_env.is_ready("search")

    addon_env.finish("search", {"search": ["addon_made_up_part"]})
    assert addon_env.is_ready("search")
    assert on_path("search")

    addon_env.begin("search")  # installing again: not ready until it has imported again
    assert not addon_env.is_ready("search")
    assert (addon_env.site_packages("search") / "addon_made_up_part.py").is_file()


def test_an_add_on_that_would_get_another_ones_library_is_not_ready(installed: Path) -> None:
    modules = {"gpu": ["addon_gpu_part"], "search": ["addon_search_part"]}
    addon_env.begin("gpu")
    put_module("gpu", "addon_gpu_part")
    put_module("gpu", "addon_shared", "OLD = True\n")
    addon_env.finish("gpu", modules)
    addon_env.begin("search")
    put_module("search", "addon_shared", "NEW = True\n")  # the earlier folder hides this
    put_module("search", "addon_search_part", "from addon_shared import NEW\n")

    with pytest.raises(RuntimeError, match="beside the others"):
        addon_env.finish("search", modules)

    assert addon_env.is_ready("gpu") and not addon_env.is_ready("search")


def test_an_add_on_goes_last_on_the_path_and_runs_no_pth_file(installed: Path) -> None:
    addon_env.begin("search")
    packages = addon_env.site_packages("search")
    (installed / "from-pth").mkdir()
    (packages / "addon.pth").write_text(f"{installed / 'from-pth'}\n", encoding="utf-8")

    addon_env.finish("search", {})

    assert sys.path[-1] == str(packages)
    assert str(installed / "from-pth") not in sys.path


def test_a_process_already_running_finds_an_add_on_installed_since(installed: Path) -> None:
    addon_env.start()  # before anything is installed
    addon_env.begin("search")
    put_module("search", "addon_installed_later", "HERE = True\n")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("addon_installed_later")

    # Another process installed it: this one only sees the note on disk.
    (addon_env.folder("search") / "ready").write_text(addon_env._stamp(), encoding="utf-8")

    assert importlib.import_module("addon_installed_later").HERE


def test_an_environment_cut_off_while_it_was_made_is_made_again(installed: Path) -> None:
    addon_env.interpreter("gpu").parent.mkdir(parents=True)
    addon_env.interpreter("gpu").write_text("half", encoding="utf-8")

    addon_env.begin("gpu")

    assert (addon_env.site_packages("gpu") / "pip").is_dir()


@pytest.mark.parametrize("key", ["gpu", "transcription", "search"])
def test_each_add_on_can_download_its_models_once_its_packages_are_in(
    key: str, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real list of parts; only the downloads are made up."""
    have: set[str] = set()
    fetched: list[str] = []

    def pip(*_: Any, addon: str, **__: Any) -> None:
        addon_env.begin(addon)
        put_module(addon, f"addon_{addon}")

    def download(name: str) -> None:
        importlib.import_module(f"addon_{key}")  # a model download needs the packages
        have.add(name)
        fetched.append(name)

    def usable() -> bool:
        return addon_env.is_ready(key)

    monkeypatch.setattr(addons, "ENV_MODULES", {k: [f"addon_{k}"] for k in addons.ENV_MODULES})
    monkeypatch.setattr(addons, "_pip_install", pip)
    monkeypatch.setattr(addons.shutil, "which", lambda _: "nvidia-smi")
    monkeypatch.setattr(addons, "_cuda_torch_ready", usable)
    monkeypatch.setattr(addons, "_gpu_extras_ready", usable)
    monkeypatch.setattr(addons, "_check_room", lambda _: None)
    monkeypatch.setattr(addons, "_download_models", lambda which, *_: download(which))
    monkeypatch.setattr(model_store, "search_ready", lambda: "search" in have)
    monkeypatch.setattr(model_store, "scan_ready", lambda: "scan" in have)
    monkeypatch.setattr(transcription, "package_ready", usable)
    monkeypatch.setattr(transcription, "model_ready", lambda _: "speech" in have)
    monkeypatch.setattr(transcription, "download_model", lambda _: download("speech"))
    monkeypatch.setattr(embeddings, "runtime_ready", usable)
    monkeypatch.setattr(embeddings, "small_model_ready", lambda: "small" in have)
    monkeypatch.setattr(embeddings, "download_small_model", lambda: download("small"))

    addons._install(key, lambda _: None)

    expected = {"gpu": ["search", "scan"], "transcription": ["speech"], "search": ["small"]}
    assert fetched == expected[key]
    assert addon_env.is_ready(key)


def test_an_installed_app_needs_room_for_the_packages_in_its_data_folder(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Usage:
        free = 100 * 1_000_000

    part = addons.Part("big packages", 500, lambda: False, lambda: None, packages=True)
    monkeypatch.setattr(addons.shutil, "disk_usage", lambda _: Usage())

    with pytest.raises(RuntimeError, match="add-on: about 500 MB"):
        addons._check_room([part])

    monkeypatch.setattr(paths, "DATA_HOME", paths.PROGRAM_DIR)  # a clone: its own Python
    addons._check_room([part])


def install_note(program: Path, version: str) -> None:
    program.mkdir(exist_ok=True)
    note = program / paths.INSTALL_NOTE
    note.write_text(json.dumps({"installed": True, "version": version}), encoding="utf-8")


@pytest.mark.parametrize("still_loads", [True, False])
def test_an_update_checks_a_ready_add_on_again_without_a_download(
    still_loads: bool, installed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "program"
    install_note(program, "1")
    monkeypatch.setattr(paths, "PROGRAM_DIR", program)
    monkeypatch.setattr(addons, "ENV_MODULES", {"search": ["addon_updated_part"]})
    monkeypatch.setattr(addons, "_state", {})
    monkeypatch.setattr(embeddings, "active_model", lambda *_: None)

    async def checked(**_: Any) -> None:
        return None

    monkeypatch.setattr("app.modules.system_check.check.get_system_check", checked)
    monkeypatch.setattr(addons, "_pip_install", lambda *_, **__: pytest.fail("downloaded"))
    addon_env.begin("search")
    put_module("search", "addon_updated_part")
    addon_env.finish("search", addons.ENV_MODULES)
    assert addon_env.is_ready("search") and addon_env.to_check_again() == []

    install_note(program, "2")  # the update
    if not still_loads:
        put_module("search", "addon_updated_part", "import addon_gone_with_the_update\n")
        shutil.rmtree(addon_env.site_packages("search") / "__pycache__", ignore_errors=True)
    assert not addon_env.is_ready("search") and addon_env.to_check_again() == ["search"]

    asyncio.run(addons.check_again_after_update())

    assert addon_env.is_ready("search") is still_loads
    assert addons._state["search"]["state"] == ("done" if still_loads else "failed")
    if not still_loads:
        assert "Press Install again" in addons._state["search"]["error"]


def test_an_environment_made_for_another_python_is_made_again(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    addon_env.begin("search")
    put_module("search", "addon_kept_part")
    addon_env.begin("search")  # the same Python: what was downloaded is kept
    assert (addon_env.site_packages("search") / "addon_kept_part.py").is_file()

    monkeypatch.setattr(sys, "base_prefix", str(installed / "another-python"))
    addon_env.begin("search")

    assert not (addon_env.site_packages("search") / "addon_kept_part.py").exists()


def test_an_install_that_leaves_a_part_unfound_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    part = addons.Part("the made-up model", 1, lambda: False, lambda: None)
    monkeypatch.setattr(addons, "_parts", lambda _: [part])
    monkeypatch.setattr(addons, "_check_room", lambda _: None)

    with pytest.raises(RuntimeError, match="cannot find the made-up model"):
        addons._install("restic", lambda _: None)
