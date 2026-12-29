"""Each install keeps its backup copies in its own folder inside the backup place.

Two computers may be given the same backup folder. Nothing outside an install's own folder is
written, pruned or counted by it. The folder's name is made once and kept in the database, so a
renamed computer or a moved data folder keeps it. A database brought to another computer gets a
new one, so it never takes over the first computer's folder.
"""

from __future__ import annotations

import hashlib
import platform
import re
import secrets
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models_system import AppSetting

INSTALL_KEY = "backup_install"


@dataclass(frozen=True)
class Install:
    folder: str  # the name of its folder inside the backup place
    # a restic repository made at the top of a backup place before this stays where it is
    top_repository: str = ""


def machine_fingerprint() -> str:
    """A digest of the id the operating system gives this computer; "" if it cannot be read."""
    found = ""
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(  # type: ignore[attr-defined]
                winreg.HKEY_LOCAL_MACHINE,  # type: ignore[attr-defined]
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,  # type: ignore[attr-defined]
            ) as key:
                found = str(winreg.QueryValueEx(key, "MachineGuid")[0])  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            listing = subprocess.run(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            match = re.search(r'"IOPlatformUUID" = "([^"]+)"', listing)
            found = match.group(1) if match else ""
        else:
            found = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        found = ""
    return hashlib.sha256(found.encode()).hexdigest()[:32] if found else ""


def _new_folder_name() -> str:
    name = platform.node().split(".")[0]
    user = Path.home().name
    if len(user) >= 3:  # the folder name can reach a cloud place: not the user's name
        name = re.sub(re.escape(user), "pc", name, flags=re.IGNORECASE)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:32] or "pc"
    return f"{name}-{secrets.token_hex(3)}"


async def this_install(db: AsyncSession, *, top_repository: str) -> Install:
    """This install's backup folder, made on first use. Commits when it makes one.

    `top_repository` is where restic was already set up, or "". On the first use a repository
    that exists was made before installs had their own folders.
    """
    machine = machine_fingerprint()
    value = await _stored(db)
    if value is None:
        await db.execute(
            insert(AppSetting)
            .values(
                key=INSTALL_KEY,
                value={
                    "folder": _new_folder_name(),
                    "machine": machine,
                    "top_repository": top_repository,
                },
            )
            .on_conflict_do_nothing()  # the other process may have made it just now
        )
        await db.commit()
        value = await _stored(db)
    elif machine and value.get("machine") and value["machine"] != machine:
        await db.execute(
            update(AppSetting)
            .where(
                AppSetting.key == INSTALL_KEY,
                AppSetting.value["machine"].astext == value["machine"],
            )
            .values(
                value={
                    "folder": _new_folder_name(),
                    "machine": machine,
                    "top_repository": "",
                }
            )
        )
        await db.commit()
        value = await _stored(db)
    assert value is not None
    return Install(str(value["folder"]), str(value.get("top_repository") or ""))


async def _stored(db: AsyncSession) -> dict[str, Any] | None:
    return await db.scalar(select(AppSetting.value).where(AppSetting.key == INSTALL_KEY))
