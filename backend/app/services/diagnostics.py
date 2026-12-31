"""The diagnostics file: what the owner can hand to someone when something is wrong.

It is built from a list, never by cleaning text. Each value is a number, a date, a yes or no, a
word from a fixed set, or the name of the app's own code. Anything else is left out and counted,
so no file, folder or project name, path, search word or key can get in. Nothing is sent or
kept: the screen shows the text and the owner saves it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
import re
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.paths import DATA_HOME, LOG_DIR, PROGRAM_DIR, STATUS_DIR
from app.services import job_queue
from app.services.api_keys import get_api_keys_status
from app.services.cost_guard import get_daily_cap_usd, get_today_spend_usd
from app.services.extractors import (
    AUDIO_VIDEO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    READER_TEXT_EXTENSIONS,
    TEXT_EXTENSIONS,
)
from app.services.hardware import graphics, ram_gb
from app.services.module_state import off_modules
from app.version import running_version

APP_DIR = PROGRAM_DIR / "backend" / "app"
LOG_FILES = ("fastapi.log", "arq.log", "watcher.log", "supervisor.log")
PARTS = ("api", "worker", "watcher")
# "move", "update" and the supervisor write logs too.
LOG_PARTS = (*PARTS, "move", "supervisor")
SERVICES = (
    "api",
    "backup",
    "cloud backup",
    "langgraph",
    "volumes",
    "watcher",
    "worker",
    "deepseek",
    "claude",
    "anthropic",
)
# First names of the libraries whose loggers may be named.
LIBRARIES = ("app", "solid_engine", "uvicorn", "arq", "sqlalchemy", "asyncio", "watchdog", "httpx")
KNOWN_EXTENSIONS = frozenset(
    TEXT_EXTENSIONS | IMAGE_EXTENSIONS | AUDIO_VIDEO_EXTENSIONS | READER_TEXT_EXTENSIONS
) | {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".zip", ".exe"}
BACKUP_ACTIONS = ("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT")
INCIDENTS = 100
LOG_ENTRIES = 200
CRASHES = 20  # printed by Python itself, without a time: often why the app does not start
READ_OF_A_LOG = 2 * 1024 * 1024  # from its end

_HEADER = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d{3} (DEBUG|INFO|WARNING|ERROR|CRITICAL) "
    r"([a-z]{1,20}) \[[^\]]{0,40}\] ([A-Za-z_][\w.]{0,79}): "
)
_FRAME = re.compile(r'\s*File "([^"]{1,400})", line (\d{1,6})(?:,|$)')
_ERROR = re.compile(r"(?:[\w]+\.){0,8}([A-Za-z_]\w{0,79})(?::|$)")
_CODE_LITERAL = re.compile(r'"([A-Z][A-Z0-9_]{2,59})"')
_MIGRATION = re.compile(r"\d{4}_[a-z0-9_]{1,60}")
_NUMBERS = re.compile(r"\d{1,6}(?:\.\d{1,6}){0,3}")

logger = logging.getLogger("solid_engine.diagnostics")


def _number_in(value: str) -> str:
    found = _NUMBERS.match(value or "")
    return found[0] if found else "other"


def _when(value: datetime | float | None) -> str:
    if value is None:
        return "never"
    if not isinstance(value, datetime):
        value = datetime.fromtimestamp(value, UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _yes(value: object) -> str:
    return "yes" if value else "no"


def own_place(path: str) -> str | None:
    """``app/...py`` when the path is a file of the app's own code, which exists here."""
    normal = path.replace("\\", "/")
    at = normal.rfind("/app/")
    if at < 0:
        return None
    inside = normal[at + len("/app/") :]
    if not re.fullmatch(r"(?:\w{1,60}/){0,6}\w{1,60}\.py", inside):
        return None
    return f"app/{inside}" if (APP_DIR / inside).is_file() else None


def error_names() -> frozenset[str]:
    """The names of the error classes this program has loaded. A made-up name is not one."""
    found: set[type] = set()
    ask: list[type] = [BaseException]
    while ask:
        kinds: list[type] = ask.pop().__subclasses__()
        for kind in kinds:
            if kind not in found:
                found.add(kind)
                ask.append(kind)
    return frozenset(kind.__name__ for kind in found)


def logger_name(name: str) -> str:
    first = name.split(".")[0]
    if name in logging.Logger.manager.loggerDict and first in LIBRARIES:
        return name
    if first == "app" and own_place(f"/{name.replace('.', '/')}.py"):
        return name
    return first if first in LIBRARIES else "other"


class Entry:
    """One warning or error of a log: what, when and where in the app, never its words."""

    def __init__(self, when: str = "", level: str = "", part: str = "", name: str = "") -> None:
        self.when, self.level, self.part, self.name = when, level, part, name
        self.errors: list[str] = []
        self.places: list[str] = []

    def line(self) -> str:
        said = [self.when or "time unknown", self.level or "ERROR", self.part, self.name]
        said += [", ".join(dict.fromkeys(self.errors)), " ".join(dict.fromkeys(self.places))]
        return " | ".join(one for one in said if one)


def read_entries(lines: Iterable[str], known: frozenset[str], part: str = "") -> list[Entry]:
    """The warnings and errors in these lines, in the one log format or as Python prints them."""
    found: list[Entry] = []
    now: Entry | None = None
    in_trace = False
    for line in lines:
        if head := _HEADER.match(line):
            now, in_trace = None, False
            if head[2] in ("WARNING", "ERROR", "CRITICAL"):
                said = head[3] if head[3] in LOG_PARTS else "other"
                now = Entry(head[1], head[2], said, logger_name(head[4]))
                found.append(now)
        elif line.startswith("Traceback (most recent call last)"):
            if now is None:
                now = Entry(part=part)
                found.append(now)
            in_trace = True
        elif frame := _FRAME.match(line):
            if now is None:
                now = Entry(part=part)
                found.append(now)
            in_trace = True
            if place := own_place(frame[1]):
                now.places.append(f"{place}:{frame[2]}")
        elif in_trace and now is not None and (error := _ERROR.match(line)):
            now.errors.append(error[1] if error[1] in known else "other error")
    return found


def _tail(path: Path) -> list[str]:
    try:
        with path.open("rb") as file:
            file.seek(max(0, path.stat().st_size - READ_OF_A_LOG))
            return file.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def log_lines_of(folder: Path = LOG_DIR) -> list[str]:
    known = error_names()
    entries: list[Entry] = []
    for name in LOG_FILES:
        lines = _tail(folder / f"{name}.1") + _tail(folder / name)
        part = {"fastapi.log": "api", "arq.log": "worker"}.get(name, name.removesuffix(".log"))
        entries += read_entries(lines, known, part)
    crashes = [entry for entry in entries if not entry.when]
    timed = sorted((entry for entry in entries if entry.when), key=lambda entry: entry.when)
    return [entry.line() for entry in crashes[-CRASHES:] + timed[-LOG_ENTRIES:]]


@lru_cache(maxsize=1)
def error_codes() -> frozenset[str]:
    """The incident codes written in the app's own source."""
    found: set[str] = {f"{name}_OUTAGE" for name in ("POSTGRES", "REDIS", "GPU")}
    for file in APP_DIR.rglob("*.py"):
        found.update(_CODE_LITERAL.findall(file.read_text(encoding="utf-8", errors="replace")))
    return frozenset(found)


async def _incidents(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    rows = await db.execute(
        select(
            SystemIncident.created_at,
            SystemIncident.service,
            SystemIncident.severity,
            SystemIncident.error_code,
            SystemIncident.traceback,
        )
        .order_by(SystemIncident.created_at.desc())
        .limit(INCIDENTS)
    )
    known, codes = error_names(), await asyncio.to_thread(error_codes)
    said = []
    for created, service, severity, code, trace in rows:
        entry = Entry(
            _when(created),
            severity.value if isinstance(severity, IncidentSeverity) else "ERROR",
            service if service in SERVICES else "other",
            code if code in codes else "other code",
        )
        for one in read_entries((trace or "").splitlines(), known):
            entry.errors += one.errors
            entry.places += one.places
        said.append(entry.line())
    return said


async def _versions(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    server = await db.scalar(text("SHOW server_version"))
    stamped = await db.scalar(text("SELECT to_regclass('alembic_version') IS NOT NULL"))
    step = stamped and await db.scalar(text("SELECT version_num FROM alembic_version"))
    step = str(step or "")
    if not (
        _MIGRATION.fullmatch(step)
        and (APP_DIR.parent / "alembic/versions" / f"{step}.py").is_file()
    ):
        step = "other"
    system = platform.system()
    release = platform.version() if system == "Windows" else platform.release()
    return [
        f"App: {_number_in(running_version())}",
        f"Database step: {step}",
        f"PostgreSQL: {_number_in(str(server))}",
        f"System: {system if system in ('Windows', 'Linux', 'Darwin') else 'other'} "
        f"{_number_in(release)}",
        f"Python: {_number_in(platform.python_version())}",
        f"Installed app: {_yes((PROGRAM_DIR / 'installed.json').is_file())}",
    ]


async def _computer(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    name, memory = await asyncio.to_thread(graphics)
    free = (await asyncio.to_thread(shutil.disk_usage, DATA_HOME)).free
    return [
        f"Memory: {ram_gb():.0f} GB",
        f"Free on the drive of the app's data: {free / 1024**3:.0f} GB",
        f"Graphics card: {_yes(name)}" + (f", {memory:.0f} GB" if name and memory else ""),
    ]


async def _parts(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    said = []
    for part in PARTS:
        try:
            at = float(json.loads((STATUS_DIR / f"{part}.json").read_text("utf-8"))["at"])
            said.append(f"{part}: last sign of life {max(0, time.time() - at):.0f} s ago")
        except (OSError, ValueError, KeyError, TypeError):
            said.append(f"{part}: no sign of life")
    return said


async def _settings(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    off = await off_modules(db)
    keys = await asyncio.to_thread(get_api_keys_status)
    said = [f"Feature: {key} {'off' if key in off else 'on'}" for key in features]
    said += [f"Cloud AI key {name} set: {_yes(one['configured'])}" for name, one in keys.items()]
    said.append(f"Cloud AI spend today: {await get_today_spend_usd(db):.2f} USD")
    said.append(f"Cloud AI daily limit: {await get_daily_cap_usd(db):.2f} USD")
    return said


async def _counts(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    roots = (await db.execute(select(WatchedRoot.local_only, WatchedRoot.enabled))).all()
    said = [
        f"Watched folders: {len(roots)}",
        f"Private: {sum(1 for private, _ in roots if private)}",
        f"Open: {sum(1 for private, _ in roots if not private)}",
        f"Paused: {sum(1 for _, enabled in roots if not enabled)}",
    ]
    states = dict(
        (await db.execute(select(Asset.status, func.count()).group_by(Asset.status))).all()
    )
    said += [f"Files {state.value}: {states.get(state, 0)}" for state in AssetStatus]
    types: dict[str, int] = {}
    for ext, count in await db.execute(select(Asset.ext, func.count()).group_by(Asset.ext)):
        kind = ext.lower() if ext.lower() in KNOWN_EXTENSIONS else "other"
        types[kind] = types.get(kind, 0) + count
    said += [f"Files of type: {kind}, {count}" for kind, count in sorted(types.items())]
    return said


async def _jobs(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    pool = await asyncio.wait_for(job_queue.connect(), 3)
    try:
        waiting = await asyncio.wait_for(pool.zcard(pool.default_queue_name), 3)
    finally:
        await pool.aclose()
    return [f"Waiting jobs: {int(waiting)}"]


async def _backups(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    backup = await db.scalar(
        select(func.max(AuditLog.created_at)).where(AuditLog.action_type.in_(BACKUP_ACTIONS))
    )
    tests = await db.execute(
        select(AuditLog.created_at, AuditLog.details)
        .where(AuditLog.action_type == "RESTORE_TEST")
        .order_by(AuditLog.created_at.desc())
        .limit(50)
    )
    rows = tests.all()

    def last(label: str, drill: bool) -> str:
        for at, details in rows:
            if ((details or {}).get("kind") == "drill") == drill:
                return f"{label}: {_when(at)}, passed: {_yes((details or {}).get('passed'))}"
        return f"{label}: never"

    return [
        f"Last backup: {_when(backup)}",
        last("Last restore test", True),
        last("Last test of a database copy", False),
    ]


async def _log_part(db: AsyncSession, features: tuple[str, ...]) -> list[str]:
    return await asyncio.to_thread(log_lines_of)


# Every part of the file. A test holds this list: a new field is added there on purpose.
SECTIONS: tuple[
    tuple[str, Callable[[AsyncSession, tuple[str, ...]], Awaitable[list[str]]]], ...
] = (
    ("Versions", _versions),
    ("This computer", _computer),
    ("Parts", _parts),
    ("Features and cloud AI", _settings),
    ("Counts", _counts),
    ("Jobs", _jobs),
    ("Backups", _backups),
    ("Incidents (newest first)", _incidents),
    ("Warnings and errors in the logs", _log_part),
)


async def diagnostics_text(db: AsyncSession, features: tuple[str, ...]) -> str:
    """The whole file. ``features`` are the keys of the parts that can be switched off. A part that cannot be read says so, and the rest is still there."""
    said = ["Solid Engine diagnostics", f"Made: {_when(datetime.now(UTC))}"]
    said.append("No file, folder or project names, paths, search words or keys are in here.")
    said.append("Times marked UTC are UTC. Times of log lines are this computer's own time.")
    for title, read in SECTIONS:
        try:
            lines = await read(db, features) or ["none"]
        except Exception as exc:  # the database or Redis may be what is wrong
            logger.warning("Diagnostics: a part could not be read", exc_info=True)
            await db.rollback()
            lines = [f"could not be read ({type(exc).__name__})"]
        said += ["", title, *(f"  {line}" for line in lines)]
    return "\n".join(said) + "\n"
