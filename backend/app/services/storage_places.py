"""Where the backup place is and which folders a cloud drive uploads. Read-only.

Core: the folder guard and the database move need these even when Backups is switched off.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models_system import AppSetting

BACKUP_TARGET_KEY = "backup_target_dir"
# The id of the mark file of the chosen folder place, kept with that place's path.
BACKUP_MARK_KEY = "backup_place_mark"


async def get_backup_target(db: AsyncSession) -> str | None:
    """The chosen backup place: the Backups page setting wins over BACKUP_TARGET_DIR in .env.

    A saved empty value means "off" and also beats `.env`.
    """
    row = await db.get(AppSetting, BACKUP_TARGET_KEY)
    if row is not None:
        return str(row.value or "").strip() or None
    return (settings.backup_target_dir or "").strip() or None


def _onedrive_registry_folders() -> list[str]:
    """OneDrive accounts and synced SharePoint libraries that Windows records, wherever they are."""
    if sys.platform != "win32":
        return []
    import winreg

    found: list[str] = []
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts"
        ) as accounts:
            for index in range(winreg.QueryInfoKey(accounts)[0]):
                with winreg.OpenKey(accounts, winreg.EnumKey(accounts, index)) as account:
                    try:
                        found.append(str(winreg.QueryValueEx(account, "UserFolder")[0]))
                    except OSError:
                        pass
                    try:
                        with winreg.OpenKey(account, "Tenants") as tenants:
                            for t in range(winreg.QueryInfoKey(tenants)[0]):
                                with winreg.OpenKey(tenants, winreg.EnumKey(tenants, t)) as tenant:
                                    for v in range(winreg.QueryInfoKey(tenant)[1]):
                                        found.append(winreg.EnumValue(tenant, v)[0])
                    except OSError:
                        pass
    except OSError:
        pass
    return found


def _dropbox_folders(env: Mapping[str, str], home: Path) -> list[str]:
    """Where Dropbox says its folders are (they can be moved anywhere)."""
    places = [env.get("APPDATA"), env.get("LOCALAPPDATA")]
    files = [Path(p) / "Dropbox" / "info.json" for p in places if p]
    files.append(home / ".dropbox" / "info.json")
    found: list[str] = []
    for info in files:
        try:
            data = json.loads(info.read_text(encoding="utf-8-sig"))
            found += [str(a["path"]) for a in data.values() if a.get("path")]
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return found


CLOUD_CACHE_SECONDS = 60
_CLOUD_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}


def forget_cloud_folders() -> None:
    """Look again next time."""
    _CLOUD_CACHE.clear()


def detect_cloud_sync_folders(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    drives: list[Path] | None = None,
) -> list[dict[str, str]]:
    """Cloud drives that sync a normal folder on this PC (read-only detection).

    The answer for this PC is remembered for a minute: pages ask several times in a row.
    """
    if env is not None or home is not None or drives is not None:
        return _find_cloud_folders(env, home, drives)
    hit = _CLOUD_CACHE.get("here")
    if hit and time.monotonic() - hit[0] < CLOUD_CACHE_SECONDS:
        return list(hit[1])
    found = _find_cloud_folders(None, None, None)
    _CLOUD_CACHE["here"] = (time.monotonic(), found)
    return list(found)


def _is_network_drive(drive: Path) -> bool:
    """A mapped network drive. Asking a disconnected one for a folder can take many seconds."""
    if sys.platform != "win32":
        return False
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(str(drive)) == 4  # DRIVE_REMOTE


def is_network_path(path: Path) -> bool:
    """On another computer: a \\\\server\\share address or a mapped drive."""
    text = str(path)
    if text.startswith(("\\\\", "//")):
        return True
    return bool(path.drive) and _is_network_drive(Path(f"{path.drive}\\"))


def _find_cloud_folders(
    env: Mapping[str, str] | None, home: Path | None, drives: list[Path] | None
) -> list[dict[str, str]]:
    env = os.environ if env is None else env
    home = home or Path.home()
    if drives is None:  # Google Drive can take any drive letter
        drives = (
            [Path(f"{letter}:\\") for letter in "DEFGHIJKLMNOPQRSTUVWXYZ"]
            if sys.platform == "win32"
            else []
        )
    candidates: list[tuple[str, str | Path | None]] = [
        ("OneDrive", env.get("OneDrive")),
        ("OneDrive", env.get("OneDriveConsumer")),
        ("OneDrive (work or school)", env.get("OneDriveCommercial")),
        ("Google Drive", home / "Google Drive"),
        ("Google Drive", home / "My Drive"),
        ("Dropbox", home / "Dropbox"),
        ("iCloud Drive", home / "iCloudDrive"),
        ("iCloud Drive", home / "Library" / "Mobile Documents"),
        ("cloud drive", home / "Library" / "CloudStorage"),
        ("Box", home / "Box"),
        ("Box", home / "Box Sync"),
    ]
    candidates += [("OneDrive", p) for p in _onedrive_registry_folders()]
    candidates += [("Dropbox", p) for p in _dropbox_folders(env, home)]
    for drive in drives:
        try:
            if _is_network_drive(drive):
                continue
            # A drive with these folders is Google Drive's own: all of it is uploaded.
            if (drive / "My Drive").is_dir() or (drive / "Shared drives").is_dir():
                candidates.append(("Google Drive", drive))
        except OSError:
            continue
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for name, raw in candidates:
        if not raw:
            continue
        path = Path(raw)
        try:
            if not path.is_dir():
                continue
        except OSError:
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        found.append({"name": name, "path": str(path)})
    return found


def plain_path(text: str) -> str:
    """Windows' long form (\\\\?\\C:\\...) in its plain spelling, so that one folder is not
    taken for two. Device paths are refused with ValueError."""
    said = text.replace("/", "\\")
    if said.upper().startswith("\\\\?\\UNC\\"):
        return "\\\\" + said[8:]
    if said.startswith("\\\\?\\") and re.match(r"[A-Za-z]:\\", said[4:]):
        return said[4:]
    if said.startswith(("\\\\.\\", "\\\\?\\", "\\??\\")):
        raise ValueError("a device path is not a folder")
    return text


def full_path(text: str) -> Path | None:
    """A folder given from outside, resolved; None unless it was said in full. A short text such
    as "Invoices" would otherwise mean a place inside the program's working folder."""
    try:
        path = Path(plain_path(text)).expanduser()
        return path.resolve() if path.is_absolute() else None
    except (OSError, ValueError, RuntimeError):
        return None


def is_inside(path: Path, parent: Path) -> bool:
    """Whether `path` is `parent` or lies below it: by its text, and else by what the folders
    are, since one folder can be spelled in several ways (a share of this PC, a mapped drive)."""
    try:
        path, parent = path.resolve(), parent.resolve()
    except (ValueError, OSError):
        return False
    if path == parent or parent in path.parents:
        return True
    try:
        wanted = parent.stat()
    except (OSError, ValueError):
        return False
    if not wanted.st_ino:  # a file system that numbers nothing cannot tell folders apart
        return False
    for step in (path, *path.parents):
        with contextlib.suppress(OSError, ValueError):
            if os.path.samestat(step.stat(), wanted):
                return True
    return False


# Folder names cloud drives use. A folder that looks like one is treated as one.
_CLOUD_NAMES = {
    "onedrive": "OneDrive",
    "dropbox": "Dropbox",
    "google drive": "Google Drive",
    "my drive": "Google Drive",
    "shared drives": "Google Drive",
    "iclouddrive": "iCloud Drive",
    "icloud drive": "iCloud Drive",
    "mobile documents": "iCloud Drive",
    "cloudstorage": "cloud drive",
    "box": "Box",
    "box sync": "Box",
    "mega": "MEGA",
    "nextcloud": "Nextcloud",
    "pcloud drive": "pCloud",
    "proton drive": "Proton Drive",
}


_CLOUD_PREFIXES = {
    "onedrive - ": "OneDrive",
    "dropbox (": "Dropbox",
    "googledrive-": "Google Drive",
}


def cloud_folder_name(path: Path, folders: list[dict[str, str]] | None = None) -> str | None:
    """The cloud drive that uploads this folder, or None. When unsure, the answer is a drive."""
    folders = detect_cloud_sync_folders() if folders is None else folders
    for item in folders:
        if is_inside(path, Path(item["path"])):
            return item["name"]
    try:
        parts = [*path.parts, *path.resolve().parts]
    except OSError:
        parts = list(path.parts)
    for part in parts:
        low = part.lower()
        if low in _CLOUD_NAMES:
            return _CLOUD_NAMES[low]
        for prefix, name in _CLOUD_PREFIXES.items():
            if low.startswith(prefix):
                return name
    return None
