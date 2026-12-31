"""Keep the app's own data folders to this account, SYSTEM and Administrators (Windows).

A folder made straight under a drive takes over the drive's rights, so every account on the computer
can read and change a database in it. Only folders that hold nothing but the app's own things are
ever changed: never a watched folder or a folder with other things in it. Elsewhere this does nothing:
the files the app makes there are already its owner's.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

from app import paths
from app.services import local_runtime

logger = logging.getLogger("solid_engine.folder_rights")

_SYSTEM, _ADMINS = "S-1-5-18", "S-1-5-32-544"
_OWNERS = {"S-1-3-0", "S-1-3-4"}  # "whoever owns it", not another account
_DATA_NAMES = ("pgdata*", "redis-data*", "before-update*", "db_snapshots*")


def _system32(name: str) -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def _run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        capture_output=True,
        check=False,
        text=True,
        errors="replace",
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


@functools.lru_cache(maxsize=1)  # one question to Windows, not one per folder
def _me() -> str:
    done = _run(_system32("whoami.exe"), "/user", "/fo", "csv", "/nh")
    found = re.search(r"S-1-[0-9-]+", done.stdout)
    if not found:
        raise OSError("This account's identifier could not be read.")
    return found[0]


def _sddl(folder: Path) -> str:
    """The folder's access list as Windows writes it, the same in every language."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    pointer = ctypes.POINTER(ctypes.c_void_p)
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        pointer,
        pointer,
        pointer,
        pointer,
        pointer,
    ]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p,
    ]
    descriptor, text = ctypes.c_void_p(), wintypes.LPWSTR()
    dacl_only, file_object = 4, 1
    code = advapi.GetNamedSecurityInfoW(
        str(folder),
        file_object,
        dacl_only,
        None,
        None,
        ctypes.byref(ctypes.c_void_p()),
        None,
        ctypes.byref(descriptor),
    )
    if code:
        raise ctypes.WinError(code)
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, dacl_only, ctypes.byref(text), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return str(text.value)
        finally:
            free(text)
    finally:
        free(descriptor)


def _full_sid(sid: str) -> str:
    """Windows writes some accounts in two letters (SY, BA, LA ...): the long form of each."""
    if sid.startswith("S-1-"):
        return sid
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    binary, text = ctypes.c_void_p(), wintypes.LPWSTR()
    if not advapi.ConvertStringSidToSidW(sid, ctypes.byref(binary)):
        return sid
    try:
        if not advapi.ConvertSidToStringSidW(binary, ctypes.byref(text)):
            return sid
        try:
            return str(text.value)
        finally:
            free(text)
    finally:
        free(binary)


def others_in(sddl: str, me: str, full_sid=_full_sid) -> list[str]:
    """The accounts, beyond the three that should, that an access list lets in."""
    if "NO_ACCESS_CONTROL" in sddl:
        return ["S-1-1-0"]  # no list at all: everyone
    mine = {me, _SYSTEM, _ADMINS} | _OWNERS
    found = []
    for entry in re.findall(r"\(([^()]*)", sddl):
        parts = entry.split(";")
        if len(parts) < 6 or parts[0] not in ("A", "OA", "XA"):
            continue
        sid = full_sid(parts[5])
        if sid not in mine and sid not in found:
            found.append(sid)
    return found


def _others(folder: Path) -> list[str] | None:
    """The other accounts that can get in, or None when that cannot be read."""
    if sys.platform != "win32":
        return []
    try:
        return others_in(_sddl(folder), _me())
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("A data folder's rights could not be read: %s", type(exc).__name__)
        return None


def open_to_others(folder: Path) -> bool:
    """True when another account is seen to get in. What cannot be read is only logged."""
    return bool(_others(folder))


def keep_private(folder: Path) -> bool:
    """Leave this account, SYSTEM and Administrators. True only when that is then read back."""
    if _others(folder) == []:
        return True
    try:
        me = _me()
        icacls = _system32("icacls.exe")
        grants = [f"*{sid}:(OI)(CI)F" for sid in (me, _SYSTEM, _ADMINS)]
        _run(icacls, str(folder), "/inheritance:r", "/grant:r", *grants)
        for sid in _others(folder) or []:  # rights given to the folder itself
            _run(icacls, str(folder), "/remove:g", f"*{sid}")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("A data folder could not be kept private: %s", type(exc).__name__)
        return False
    return _others(folder) == []


def holds_only(folder: Path, names: tuple[str, ...] = _DATA_NAMES) -> bool:
    try:
        return all(any(fnmatch(item.name, name) for name in names) for item in folder.iterdir())
    except OSError:
        return False


def own_folders() -> list[Path]:
    """The folders that exist now and are the app's alone."""
    data = local_runtime.data_root()
    found = [paths.RUNTIME_DIR]
    if paths.BUNDLED_DIR is not None:
        found.append(paths.DATA_HOME)
    if holds_only(data):
        found.append(data)
    found += [data / name for name in ("pgdata", "redis-data", "before-update")]
    if holds_only(data / "db_snapshots", ("solid_engine_*",)):
        found.append(data / "db_snapshots")
    return [folder for folder in dict.fromkeys(found) if folder.is_dir()]


def shared_folders() -> list[Path]:
    return [folder for folder in own_folders() if open_to_others(folder)]


def make_private() -> list[Path]:
    """Correct every one of them; returns those not proven private afterwards."""
    return [folder for folder in own_folders() if not keep_private(folder)]
