"""Where the installed app puts the add-ons a person installs.

The program folder is replaced by every update, so an add-on goes into an environment of its own
in the data folder, one for each add-on and Python version. It sees the libraries that came with
the app and holds only what they lack. It counts as installed once its libraries have imported:
until then no part of the app looks into it, so a half-finished install is never taken for a
ready one. Its folder goes at the end of ``sys.path``, so the app's own libraries win, and none
of its ``.pth`` files is run. A clone has none of this: its add-ons go into ``backend/.venv`` as before.

Standard library only: every process of the app reads it as it starts.
"""

from __future__ import annotations

import importlib
import logging
import os
import subprocess
import sys
import venv
from importlib.machinery import ModuleSpec, PathFinder
from pathlib import Path

from app import paths

logger = logging.getLogger("solid_engine.addons")
_READY = "ready"
_CHECK_TIMEOUT = 600


def used() -> bool:
    """True for an installed app, whose data is outside its program folder."""
    return paths.DATA_HOME.resolve() != paths.PROGRAM_DIR.resolve()


def _root() -> Path:
    return paths.DATA_HOME / "addons" / f"py{sys.version_info.major}.{sys.version_info.minor}"


def folder(key: str) -> Path:
    return _root() / key


def interpreter(key: str) -> Path:
    if os.name == "nt":
        return folder(key) / "Scripts" / "python.exe"
    return folder(key) / "bin" / "python"


def site_packages(key: str) -> Path:
    if os.name == "nt":
        return folder(key) / "Lib" / "site-packages"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return folder(key) / "lib" / version / "site-packages"


def is_ready(key: str) -> bool:
    return (folder(key) / _READY).is_file()


def begin(key: str) -> str:
    """Before packages are installed: the Python to install with. Not ready from here on."""
    (folder(key) / _READY).unlink(missing_ok=True)  # our own note
    # An environment whose making was cut off has no pip: make it again from nothing.
    if not (interpreter(key).exists() and (site_packages(key) / "pip").is_dir()):
        venv.EnvBuilder(
            system_site_packages=True,
            with_pip=True,
            clear=True,
            symlinks=os.name != "nt",  # a copy of a bundled Python may not find its library
        ).create(folder(key))
    return str(interpreter(key))


def _ready_keys() -> list[str]:
    """The add-ons that are ready, in the order the app puts them on the path."""
    if not _root().is_dir():
        return []
    return sorted(found.name for found in _root().iterdir() if is_ready(found.name))


def finish(key: str, modules: dict[str, list[str]]) -> None:
    """After the packages: ready only if they import the way the app will import them.

    ``modules`` names each add-on's libraries. The ready add-ons are imported with this one:
    they share one process, where an earlier folder's library hides a later one's.
    """
    if not used() or not folder(key).is_dir() or is_ready(key):
        return
    keys = sorted({*_ready_keys(), key})
    code = (
        "import importlib, sys; split = int(sys.argv[1]); "
        "sys.path.extend(sys.argv[2:split]); "
        "[importlib.import_module(name) for name in sys.argv[split:]]"
    )
    folders = [str(site_packages(k)) for k in keys]
    names = [name for k in keys for name in modules.get(k, [])]
    done = subprocess.run(
        [sys.executable, "-c", code, str(len(folders) + 2), *folders, *names],
        check=False,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=_CHECK_TIMEOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if done.returncode != 0:
        logger.warning("Add-on %s does not import:\n%s", key, done.stderr[-2000:])
        raise RuntimeError(
            "The add-on did not install completely, or does not load beside the others. "
            "Press Install again."
        )
    (folder(key) / _READY).write_text("ready\n", encoding="utf-8")
    add_to_path()
    importlib.invalidate_caches()


def add_to_path() -> bool:
    """Let this process import from the add-ons that are ready. True when it added one."""
    if not used():
        return False
    added = False
    for key in _ready_keys():
        packages = str(site_packages(key))
        if packages not in sys.path:
            sys.path.append(packages)
            added = True
    if added:
        importlib.invalidate_caches()
    return added


class _InstalledSince:
    """Last in line: a library not found may belong to an add-on installed since this process
    started (the workers are not the process that installs)."""

    @staticmethod
    def find_spec(name: str, path: object = None, target: object = None) -> ModuleSpec | None:
        if path is None and add_to_path():
            return PathFinder.find_spec(name)
        return None


def start() -> None:
    """Once per process, as the app is first imported. Does nothing in a clone."""
    if used():
        add_to_path()
        sys.meta_path.append(_InstalledSince)
