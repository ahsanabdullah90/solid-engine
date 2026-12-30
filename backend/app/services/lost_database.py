"""The database folder named in DATA_DIR is not there: ask where it is, and take only the same one.

At each good start the app notes which database it ran (PostgreSQL's system identifier, its last
checkpoint and the watched folders). When the folder is later moved or renamed, the start shows a
window; a folder chosen there is taken only when it holds that database. Then the DATA_DIR line of
.env is the one thing changed. A new, empty database is never offered here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.config import REPO_ROOT, settings
from app.paths import ENV_FILE, RUNTIME_DIR
from app.services import local_runtime, local_setup
from app.services.root_marker import MARKER_NAME
from app.services.storage_places import (
    cloud_folder_name,
    detect_cloud_sync_folders,
    is_inside,
    is_network_path,
)

logger = logging.getLogger("solid_engine.lost_database")

NOTE_NAME = "database-identity.json"
_LINE = re.compile(rb"^\s*(?:export\s+)?DATA_DIR\s*=", re.IGNORECASE)


@dataclass(frozen=True)
class Identity:
    system: str
    checkpoint: str  # as PostgreSQL wrote it, in the C locale


class Ui(Protocol):
    def ask(self, text: str) -> str | None:
        """ "again", "show", or None to give up."""

    def pick(self) -> str | None: ...

    def confirm(self, text: str) -> bool: ...


class Refused(Exception):
    """The chosen folder is not taken; the words say why."""


def note_path() -> Path:
    return RUNTIME_DIR / NOTE_NAME


def read_note() -> dict:
    try:
        note = json.loads(note_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


def identity(pgdata: Path) -> Identity | None:
    """Which database a folder holds, or None when that cannot be told."""
    binary = local_runtime.pinned_pg_binary("pg_controldata") or local_runtime.pgserver_binary(
        "pg_controldata"
    )
    if binary is None:
        return None
    try:
        done = subprocess.run(
            [binary, local_runtime.postgres_path(pgdata)],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            env={**os.environ, "LANG": "C", "LC_ALL": "C", "LC_MESSAGES": "C"},
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    said = {}
    for line in done.stdout.splitlines():
        name, colon, value = line.partition(":")
        if colon:
            said[name.strip()] = value.strip()
    system = said.get("Database system identifier")
    if done.returncode or not system:
        return None
    return Identity(system, said.get("Time of latest checkpoint", ""))


def _when(checkpoint: str) -> datetime | None:
    for form in ("%a %b %d %H:%M:%S %Y", "%m/%d/%y %H:%M:%S"):  # Linux, Windows
        try:
            return datetime.strptime(checkpoint, form)
        except ValueError:
            continue
    return None


def _last_known(note: dict) -> datetime | None:
    """The newest moment the app knows of its database: the checkpoint it noted, or the good
    start itself. A copy saved before that start can carry the very checkpoint noted then."""
    seen = [_when(str(note.get("checkpoint", "")))]
    try:
        started = datetime.fromisoformat(str(note.get("noted", "")))
        seen.append(started.astimezone().replace(tzinfo=None))  # PostgreSQL writes local time
    except ValueError:
        pass
    return max((when for when in seen if when), default=None)


async def _watched() -> list[str]:
    import asyncpg

    p = local_runtime.db_params()
    conn = await asyncpg.connect(
        host=p["host"],
        port=p["port"],
        user=p["user"],
        password=p["password"],
        database=p["database"],
        timeout=10,
    )
    try:
        return [row[0] for row in await conn.fetch("SELECT root_path FROM watched_roots")]
    finally:
        await conn.close()


def remember() -> None:
    """Note which database just started. Never in the way of a start."""
    try:
        if local_runtime.db_params()["host"] not in local_runtime.LOCAL_HOSTS:
            return
        found = identity(local_runtime.pgdata_dir())
        if found is None:
            return
        try:
            watched = asyncio.run(_watched())
        except Exception:  # a new database has no tables yet
            watched = read_note().get("watched", [])
        note = {
            "system": found.system,
            "checkpoint": found.checkpoint,
            "folder": str(local_runtime.data_root()),
            "noted": datetime.now(UTC).isoformat(timespec="seconds"),
            "watched": watched,
        }
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        temp = note_path().with_name(NOTE_NAME + ".tmp")
        temp.write_text(json.dumps(note, indent=1), encoding="utf-8")
        os.replace(temp, note_path())
    except Exception as exc:
        logger.warning("The database could not be noted: %s", type(exc).__name__)


def is_lost() -> bool:
    """DATA_DIR names a place that does not hold the database this app ran."""
    if not settings.data_dir.strip():
        return False
    if local_runtime.db_params()["host"] not in local_runtime.LOCAL_HOSTS:
        return False
    if local_runtime.uses_local_database():
        return False
    if not local_runtime.data_root().is_dir():
        return True
    log = RUNTIME_DIR / "logs" / "postgres.log"  # written only once a database was started
    return note_path().is_file() or (log.is_file() and log.stat().st_size > 0)


def root_of(chosen: Path) -> Path:
    """The data folder the choice means: it, or the one around a chosen ``pgdata``."""
    if (chosen / "pgdata" / "PG_VERSION").is_file():
        return chosen
    if chosen.name == "pgdata" and (chosen / "PG_VERSION").is_file():
        return chosen.parent
    raise Refused(
        f"There is no Solid Engine database in {chosen}. Choose the folder that holds the "
        "folder called pgdata."
    )


def check_place(folder: Path, watched: list[str]) -> None:
    """The places a database may not live in, as when it is moved on purpose."""
    if is_network_path(folder):
        raise Refused("The database folder cannot be on a network drive.")
    if is_inside(folder, REPO_ROOT):
        raise Refused("The database folder cannot be inside the app folder.")
    if synced := cloud_folder_name(folder, detect_cloud_sync_folders()):
        raise Refused(
            f"The database folder cannot be inside a {synced} folder: it would be synced."
        )
    if any((place / MARKER_NAME).is_file() for place in (folder, *folder.parents)):
        raise Refused("The database folder cannot be inside a watched folder.")
    for name in watched:
        root = Path(name)
        if is_inside(folder, root) or is_inside(root, folder):
            raise Refused("The database folder cannot be inside (or hold) a watched folder.")


def write_data_dir(env_file: Path, folder: Path) -> None:
    """Put ``folder`` on the DATA_DIR line. Every other byte of the file stays as it was."""
    value = str(folder)
    if value != value.strip() or "#" in value or value[:1] in "\"'":
        value = "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    line = f"DATA_DIR={value}".encode()
    old = env_file.read_bytes() if env_file.exists() else b""
    if env_file.exists() and not env_file.stat().st_mode & stat.S_IWUSR:
        raise Refused(
            f"The settings file {env_file} is read-only, so it was not changed. Untick "
            "Read-only in its properties, then try again."
        )
    lines, placed = [], False
    for part in old.splitlines(keepends=True):
        mark = b"\xef\xbb\xbf" if part.startswith(b"\xef\xbb\xbf") else b""
        body = part[len(mark) :]
        ours = _LINE.match(body)
        if ours:
            placed = True
        lines.append(mark + line + body[len(body.rstrip(b"\r\n")) :] if ours else part)
    if not placed:
        ending = b"\r\n" if b"\r\n" in old else b"\n"
        if lines and not lines[-1].endswith((b"\n", b"\r")):
            lines.append(ending)
        lines.append(line + ending)
    temp = env_file.with_name(f"{env_file.name}.tmp")
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "wb") as out:
            out.write(b"".join(lines))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, env_file)
    finally:
        temp.unlink(missing_ok=True)  # our own half-written copy: it holds the passwords


def _date(path: Path) -> str:
    try:
        changed = (path / "pgdata" / "global" / "pg_control").stat().st_mtime
    except OSError:
        return "an unknown time"
    return datetime.fromtimestamp(changed).strftime("%d %B %Y at %H:%M")


def take(chosen: Path, ui: Ui, env_file: Path) -> bool:
    """Use the chosen folder if it may be used. False: the person said no. Refused says why."""
    folder = root_of(chosen.resolve())
    note = read_note()
    check_place(folder, note.get("watched", []))
    if local_setup.set_in_environment("DATA_DIR"):
        raise Refused("DATA_DIR is set as an environment variable, so the app cannot change it.")
    found = identity(folder / "pgdata")
    if found is None:
        raise Refused(f"The database in {folder} could not be read, so it is not used.")
    if not note.get("system"):
        question = (
            f"The app has no note of which database it used last, so it cannot check this one. "
            f"The database in {folder} was last changed on {_date(folder)}. Use it?"
        )
        if not ui.confirm(question):
            return False
    elif found.system != note["system"]:
        raise Refused(
            f"{folder} holds a different database from the one this app used, so it is not used."
        )
    else:
        had, has = _last_known(note), _when(found.checkpoint)
        if had and has and has < had:
            question = (
                f"{folder} may hold an older copy of your database. It was last saved on "
                f"{has:%d %B %Y at %H:%M}, and the app ran a newer one on {had:%d %B %Y at %H:%M}. "
                "What was done since would not be in it. Use this one anyway?"
            )
            if not ui.confirm(question):
                return False
    write_data_dir(env_file, folder)
    settings.data_dir = str(folder)
    return True


def settle(ui: Ui, env_file: Path | None = None) -> None:
    """Return once the database folder is there again; raise when the person gives up."""
    env_file = env_file or ENV_FILE
    said = ""
    while is_lost():
        text = (
            f"The database folder was not found:\n{local_runtime.data_root()}\n\n"
            "Was it moved, or is its drive off? Nothing has been deleted by the app."
        )
        answer = ui.ask(f"{text}\n\n{said}" if said else text)
        said = ""
        if answer is None:
            raise local_runtime.LocalRuntimeError(
                f"The database folder {local_runtime.data_root()} (DATA_DIR in .env) was not "
                "found. Connect its drive or move it back, then start again."
            )
        if answer != "show":
            continue
        chosen = ui.pick()
        if not chosen:
            continue
        try:
            take(Path(chosen), ui, env_file)
        except Refused as exc:
            said = str(exc)
        except OSError as exc:
            said = f"The settings file could not be changed ({type(exc).__name__}). Try again."
