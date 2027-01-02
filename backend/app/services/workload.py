"""Workload control: how much work each folder gets, and when background work may run.

Work levels (a subfolder inherits its parent's level unless it has its own):
- skip: ignored completely.
- list: name, size and dates only. The file is never opened and the folder is not watched
  live; the nightly scan keeps the list current.
- read: listed and read (text, scans, speech) so it can be searched; never sorted by AI.
- full: read, searched, sorted and checked for duplicates.

Built-in caps that no setting can raise: system and program folders, program files and very
large files are listed only.

Heavy background work (reading, scans, transcripts, search vectors) runs one task at a time,
at low priority, and only when the guard allows it: not paused, plugged in, inside the chosen
schedule and with the PC not busy.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetStatus
from app.db.models_system import AppSetting
from app.services.extractors import AUDIO_VIDEO_EXTENSIONS

logger = logging.getLogger(__name__)


class WorkLevel(str, enum.Enum):
    SKIP = "skip"
    LIST = "list"
    READ = "read"
    FULL = "full"


_RANK = {WorkLevel.SKIP: 0, WorkLevel.LIST: 1, WorkLevel.READ: 2, WorkLevel.FULL: 3}

LEVEL_LABELS = {
    WorkLevel.SKIP: "Skip",
    WorkLevel.LIST: "List only",
    WorkLevel.READ: "Read",
    WorkLevel.FULL: "Full",
}


def lower_of(a: WorkLevel, b: WorkLevel) -> WorkLevel:
    return a if _RANK[a] <= _RANK[b] else b


def as_level(value: str | None, default: WorkLevel = WorkLevel.FULL) -> WorkLevel:
    try:
        return WorkLevel(value) if value else default
    except ValueError:
        return default


# --------------------------------------------------------------------------- built-in caps
# Folder names that hold the operating system or installed programs. Matched directly under
# a drive (C:\Windows, D:\Program Files) or anywhere for per-user program data.
_SYSTEM_TOP = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "$recycle.bin",
    "$windows.~bt",
    "$windows.~ws",
    "system volume information",
    "recovery",
    "msocache",
    "perflogs",
}
_SYSTEM_ANYWHERE = {"appdata", "windowsapps", "steamapps"}
_POSIX_TOP = {
    "bin",
    "boot",
    "dev",
    "etc",
    "lib",
    "lib64",
    "opt",
    "proc",
    "sbin",
    "snap",
    "sys",
    "usr",
    "var",
    "system",
    "library",
    "applications",
}
_SYSTEM_ENV_VARS = (
    "SystemRoot",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "ProgramData",
    "LOCALAPPDATA",
    "APPDATA",
)

# Programs, system files and disk images: listed, never opened.
PROGRAM_EXTENSIONS = frozenset(
    {
        ".exe", ".dll", ".sys", ".drv", ".ocx", ".cpl", ".scr", ".efi", ".mui", ".cat",
        ".msi", ".msp", ".msu", ".cab", ".appx", ".msix", ".apk", ".dmg", ".pkg", ".deb",
        ".rpm", ".iso", ".img", ".vhd", ".vhdx", ".vmdk", ".qcow2", ".wim", ".esd", ".pak",
        ".pdb", ".obj", ".lib", ".so", ".dylib", ".o", ".a", ".pyc", ".pyd", ".class", ".node",
    }
)  # fmt: skip


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _system_dirs() -> list[str]:
    dirs = []
    for var in _SYSTEM_ENV_VARS:
        value = os.environ.get(var)
        if value:
            dirs.append(_norm(value))
    return dirs


_SYSTEM_DIRS = _system_dirs()


def is_system_path(path: str | Path) -> bool:
    """True for operating-system and installed-program folders (and anything inside them)."""
    if not settings.protect_system_folders:
        return False
    norm = _norm(path)
    for d in _SYSTEM_DIRS:
        if norm == d or norm.startswith(d.rstrip("\\/") + os.sep):
            return True
    parts = [p.lower() for p in Path(norm).parts]
    if len(parts) < 2:
        return False
    if os.name == "nt":
        if parts[1] in _SYSTEM_TOP:
            return True
    elif parts[1] in _POSIX_TOP:
        return True
    return any(p in _SYSTEM_ANYWHERE for p in parts[1:])


def max_read_bytes() -> int:
    return max(1, int(settings.max_read_file_mb)) * 1024 * 1024


def file_level(folder_level: WorkLevel, path: Path, size_bytes: int) -> WorkLevel:
    """The level a single file gets inside a folder of `folder_level`."""
    if _RANK[folder_level] <= _RANK[WorkLevel.LIST]:
        return folder_level
    ext = path.suffix.lower()
    if ext in PROGRAM_EXTENSIONS:
        return WorkLevel.LIST
    if size_bytes > max_read_bytes() and ext not in AUDIO_VIDEO_EXTENSIONS:
        return WorkLevel.LIST  # sound and video only have their first 30 minutes transcribed
    return folder_level


# --------------------------------------------------------------------------- folder levels
def _fold(key: str) -> str:
    return key.casefold() if os.name == "nt" else key


def normalize_folder_key(root_path: str, folder: str) -> str:
    """Store a subfolder as its path relative to the watched folder, with '/' separators.

    Accepts an absolute path inside the folder or a relative one. Raises ValueError otherwise.
    """
    root = Path(root_path).resolve()
    raw = Path(folder.strip().strip('"'))
    candidate = (raw if raw.is_absolute() else root / raw).resolve()
    try:
        rel = candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"'{folder}' is not inside {root}.") from exc
    key = rel.as_posix()
    if key in ("", "."):
        raise ValueError("Set the watched folder's own level instead.")
    return key


def folder_level(
    root_path: str, root_level: str | None, folder_levels: dict[str, str] | None, folder: Path
) -> WorkLevel:
    """Level of `folder` (a directory inside the watched folder): the closest setting wins."""
    level = as_level(root_level)
    if folder_levels:
        try:
            rel = _fold(folder.resolve().relative_to(Path(root_path).resolve()).as_posix())
        except ValueError:
            rel = None
        if rel is not None and rel != ".":
            best = ""
            for key, value in folder_levels.items():
                k = _fold(key)
                if (rel == k or rel.startswith(k + "/")) and len(k) > len(best):
                    best, level = k, as_level(value)
    if is_system_path(folder):
        level = lower_of(level, WorkLevel.LIST)
    return level


def root_folder_level(root: Any, folder: Path) -> WorkLevel:
    return folder_level(
        root.root_path,
        getattr(root, "processing_level", None),
        getattr(root, "folder_levels", None),
        folder,
    )


def watches_live(root: Any) -> bool:
    """A folder needs live watching only if some part of it is read (not just listed)."""
    top = root_folder_level(root, Path(root.root_path))
    if _RANK[top] >= _RANK[WorkLevel.READ]:
        return True
    return any(
        _RANK[as_level(v)] >= _RANK[WorkLevel.READ]
        for v in (getattr(root, "folder_levels", None) or {}).values()
    ) and not is_system_path(root.root_path)


# --------------------------------------------------------------------------- user settings
WORKLOAD_KEY = "workload"
WATCHER_PAUSE_KEY = "watcher_global_pause"  # set by "Pause everything"
SCHEDULES = ("anytime", "idle", "night")
APPROVAL_MODES = ("manual", "auto")
RUN_NOW_SECONDS = 30 * 60
NIGHT_START, NIGHT_END = 22, 7


@dataclass
class WorkloadSettings:
    paused: bool
    schedule: str
    approval_mode: str
    run_now_until: float  # epoch seconds; 0 when not set

    @property
    def run_now(self) -> bool:
        return self.run_now_until > time.time()


async def load_settings(db: AsyncSession) -> WorkloadSettings:
    row = await db.get(AppSetting, WORKLOAD_KEY)
    stored: dict[str, Any] = row.value if row is not None and isinstance(row.value, dict) else {}
    paused = await db.get(AppSetting, WATCHER_PAUSE_KEY) is not None
    schedule = stored.get("schedule", settings.work_schedule)
    mode = stored.get("approval_mode", settings.approval_mode)
    return WorkloadSettings(
        paused=paused,
        schedule=schedule if schedule in SCHEDULES else "idle",
        approval_mode=mode if mode in APPROVAL_MODES else "manual",
        run_now_until=float(stored.get("run_now_until") or 0),
    )


async def save_settings(db: AsyncSession, changes: dict[str, Any]) -> WorkloadSettings:
    if "schedule" in changes and changes["schedule"] not in SCHEDULES:
        raise ValueError(f"Schedule must be one of {', '.join(SCHEDULES)}.")
    if "approval_mode" in changes and changes["approval_mode"] not in APPROVAL_MODES:
        raise ValueError(f"Approval mode must be one of {', '.join(APPROVAL_MODES)}.")
    row = await db.get(AppSetting, WORKLOAD_KEY)
    value = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
    value.update({k: v for k, v in changes.items() if v is not None})
    if row is None:
        db.add(AppSetting(key=WORKLOAD_KEY, value=value))
    else:
        row.value = value
    await db.commit()
    return await load_settings(db)


# --------------------------------------------------------------------------- the guard
REASONS = {
    "module_state_unreadable": (
        "Waiting: which features are switched off could not be read. It is tried again."
    ),
    "paused": "Paused. Press Resume everything to go on.",
    "battery": "Waiting: the laptop is on battery. Work resumes when it is plugged in.",
    "in_use": "Waiting: you are using the PC. Work starts after {minutes} minutes without "
    "keyboard or mouse.",
    "busy": "Waiting: the PC is busy with other programs.",
    "night": "Waiting for night (10 PM to 7 AM).",
}


def describe_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    return REASONS.get(reason, reason).format(minutes=max(1, settings.idle_after_seconds // 60))


def on_battery() -> bool:
    try:
        import psutil

        battery = psutil.sensors_battery()
    except Exception:
        return False
    return battery is not None and battery.power_plugged is False


def seconds_since_input() -> float | None:
    """Seconds since the last keyboard or mouse use (Windows), else None (unknown)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _LastInput(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = _LastInput()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        return ((tick - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:
        return None


def others_cpu_percent(sample_seconds: float = 1.0) -> float:
    """Processor use by everything except this process, in percent of the whole machine."""
    try:
        import psutil

        me = psutil.Process()
        me.cpu_percent(None)
        psutil.cpu_percent(None)
        time.sleep(sample_seconds)
        total = psutil.cpu_percent(None)
        mine = me.cpu_percent(None) / max(1, psutil.cpu_count() or 1)
        return max(0.0, total - mine)
    except Exception:
        return 0.0


def is_night(now: datetime | None = None) -> bool:
    hour = (now or datetime.now()).hour
    return hour >= NIGHT_START or hour < NIGHT_END


def blocked_reason(ws: WorkloadSettings, *, sample_seconds: float = 1.0) -> str | None:
    """Why heavy background work must wait now, or None when it may run. Blocking: use a thread."""
    if ws.paused:
        return "paused"
    if not settings.workload_guard_enabled or ws.run_now:
        return None
    if on_battery():
        return "battery"
    if ws.schedule == "night" and not is_night():
        return "night"
    if ws.schedule == "idle":
        idle = seconds_since_input()
        if idle is not None and idle < settings.idle_after_seconds:
            return "in_use"
    if others_cpu_percent(sample_seconds) > settings.busy_cpu_percent:
        return "busy"
    return None


async def check_guard(db: AsyncSession) -> str | None:
    ws = await load_settings(db)
    if ws.paused:
        return "paused"
    return await asyncio.to_thread(blocked_reason, ws)


# One heavy task at a time in the worker (reading, scans, transcripts, search vectors).
heavy_lock = asyncio.Lock()

# Set when the worker is asked to stop: a long job ends after the file it is on.
stop_asked = asyncio.Event()


def lower_process_priority() -> None:
    """Run the background worker below normal priority so the user's programs always come first."""
    try:
        import psutil

        me = psutil.Process()
        if sys.platform == "win32":
            me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            me.ionice(psutil.IOPRIO_LOW)
        else:
            me.nice(10)
    except Exception as exc:  # never stop the worker over this
        logger.warning("Could not lower the worker's priority: %s", exc)


# --------------------------------------------------------------------------- status
WORKLOAD_STATUS_KEY = "solid_engine:workload:last"  # the worker's last decision (Redis)


def last_check_payload(reason: str | None, waiting: int) -> dict[str, Any]:
    return {"at": datetime.now(UTC).isoformat(), "reason": reason, "waiting": waiting}


async def _count(db: AsyncSession, *where: Any) -> int:
    return int(await db.scalar(select(func.count()).select_from(Asset).where(*where)) or 0)


async def workload_status(
    db: AsyncSession, last: dict[str, Any] | None, to_sort: int = 0
) -> dict[str, Any]:
    """Settings plus what background work is doing, in plain words, for the Dashboard."""
    ws = await load_settings(db)
    gone = [AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED]
    not_listed = Asset.work_level.is_distinct_from(WorkLevel.LIST.value)
    waiting = await _count(db, Asset.status == AssetStatus.NEW, not_listed)
    listed = await _count(db, Asset.work_level == WorkLevel.LIST.value, Asset.status.not_in(gone))
    read = await _count(db, Asset.status.not_in([*gone, AssetStatus.NEW]), not_listed)
    if ws.paused:
        state, reason = "paused", "paused"
    elif waiting == 0 and to_sort == 0:
        state, reason = "up_to_date", None
    elif last and last.get("reason"):
        state, reason = "waiting", str(last["reason"])
    else:
        state, reason = "working", None
    return {
        "paused": ws.paused,
        "schedule": ws.schedule,
        "approval_mode": ws.approval_mode,
        "run_now_until": (
            datetime.fromtimestamp(ws.run_now_until, UTC).isoformat() if ws.run_now else None
        ),
        "state": state,
        "reason": describe_reason(reason),
        "waiting_to_read": waiting,
        "listed_only": listed,
        "read": read,
        "checked_at": (last or {}).get("at"),
    }
