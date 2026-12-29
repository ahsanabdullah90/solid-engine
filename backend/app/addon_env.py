"""Where the installed app puts the add-ons a person installs.

The program folder is replaced by every update, so an add-on goes into an environment of its own
in the data folder, one for each add-on and Python version. It sees the libraries that came with
the app and holds only what they lack. It counts as installed once its libraries have imported:
until then no part of the app looks into it, so a half-finished install is never taken for a
ready one. A clone has none of this: its add-ons go into ``backend/.venv`` as before.

Standard library only: every process of the app reads it as it starts.
"""

from __future__ import annotations

import importlib
import os
import site
import subprocess
import sys
import venv
from importlib.machinery import ModuleSpec, PathFinder
from pathlib import Path

from app import paths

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
        venv.EnvBuilder(system_site_packages=True, with_pip=True, clear=True).create(folder(key))
    return str(interpreter(key))


def finish(key: str, modules: list[str]) -> None:
    """After the packages: ready only if they import the way the app will import them."""
    if not used() or not folder(key).is_dir() or is_ready(key):
        return
    code = (
        "import importlib, site, sys; site.addsitedir(sys.argv[1]); "
        "[importlib.import_module(name) for name in sys.argv[2:]]"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(site_packages(key)), *modules],
        check=False,
        capture_output=True,
        timeout=_CHECK_TIMEOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if done.returncode != 0:
        raise RuntimeError("The add-on did not install completely. Press Install again.")
    (folder(key) / _READY).write_text("ready\n", encoding="utf-8")
    add_to_path()


def add_to_path() -> bool:
    """Let this process import from the add-ons that are ready. The app's own libraries win.

    True when it added one.
    """
    if not used() or not _root().is_dir():
        return False
    added = False
    for found in sorted(_root().iterdir()):
        packages = site_packages(found.name)
        if is_ready(found.name) and str(packages) not in sys.path:
            site.addsitedir(str(packages))
            added = True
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
    """Once per process, as the app is first imported."""
    add_to_path()
    sys.meta_path.append(_InstalledSince)
