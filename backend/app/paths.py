"""Where the files the app writes live. Anything that needs one of these places asks here.

``PROGRAM_DIR`` holds the program: code, built screens, libraries. ``DATA_HOME`` holds what
belongs to the person using it: ``.env``, secrets, database, models, logs. A clone keeps both in
one folder. An installed app, marked by ``installed.json`` in its program folder (only the build
writes it), keeps ``DATA_HOME`` outside the program, laid out the same way. No setting chooses
this. A clone has its launchers at its top and an installed app never does, so a folder with
neither the note nor a launcher is a damaged installation. An app that cannot tell does not
start: as a clone it would write into the program folder, which every update replaces.
This module imports nothing from the app: ``app.config`` reads it first.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

INSTALL_NOTE = "installed.json"
DATA_FOLDER = "SolidEngineData"
CLONE_FILES = ("start.sh", "SolidEngine.bat")  # never in the installer's package


def data_home(program: Path, environment: Mapping[str, str]) -> Path:
    """Where this copy keeps what belongs to its user. Stops the start when it cannot be told."""
    note = program / INSTALL_NOTE
    try:
        note.lstat()
    except FileNotFoundError:
        if any((program / name).is_file() for name in CLONE_FILES):
            return program  # a clone
    except OSError:
        pass  # something is there: it must be readable, below
    try:
        installed = json.loads(note.read_text(encoding="utf-8-sig"))["installed"] is True
    except (OSError, ValueError, KeyError, TypeError):
        installed = False
    if not installed:
        raise SystemExit(
            f"Solid Engine did not start: its installation is damaged ({INSTALL_NOTE} is missing or "
            "cannot be read). Install it again. Your data is not touched."
        )
    local = environment.get("LOCALAPPDATA", "")
    if not local or not Path(local).is_absolute():
        raise SystemExit(
            "Solid Engine did not start: Windows did not say where your app data is kept "
            "(LOCALAPPDATA). Sign out of Windows and in again, then start it."
        )
    home = Path(local) / DATA_FOLDER
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SystemExit(
            f"Solid Engine did not start: its data folder {home} cannot be made "
            f"({type(exc).__name__})."
        ) from exc
    return home


def program_root(program: Path, home: Path) -> Path:
    """The folder that is the app's own. The installer keeps the program in ``current`` and
    uninstalling removes all of its parent, so an installed app owns the parent too."""
    if home != program and program.name.casefold() == "current":
        return program.parent
    return program


PROGRAM_DIR = Path(__file__).resolve().parents[2]
DATA_HOME = data_home(PROGRAM_DIR, os.environ)
PROGRAM_ROOT = program_root(PROGRAM_DIR, DATA_HOME)

ENV_FILE = DATA_HOME / ".env"
SECRETS_DIR = DATA_HOME / "backend" / ".solid_cache" / "secrets"
CRASH_LOG = DATA_HOME / "backend" / ".solid_cache" / "logs" / "crash_report.jsonl"
# The database (unless DATA_DIR says otherwise), Redis and the downloaded programs.
RUNTIME_DIR = DATA_HOME / ".solid_runtime"
# The database and Redis programs an installed app ships with. A clone downloads its own.
BUNDLED_DIR = PROGRAM_DIR / "bundled" if DATA_HOME != PROGRAM_DIR else None
STATUS_DIR = RUNTIME_DIR / "status"  # what each running part says about itself
LOG_DIR = DATA_HOME / ".solid_logs"
MOVE_DONE_FILE = LOG_DIR / "move-done.request"  # the move part asks the supervisor to go on
RESTART_FILE = LOG_DIR / "restart.request"  # the app asks the supervisor to start it again
MODELS_DIR = DATA_HOME / ".solid_models"
THUMBNAILS_DIR = DATA_HOME / ".solid_cache" / "thumbnails"
# Pictures of scanned pages while they are read. Cleared by the app, so no setting moves it.
PAGES_DIR = DATA_HOME / ".solid_cache" / "pages"
