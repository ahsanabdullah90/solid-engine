"""Opening the backup of another computer from the new one.

The backup is only read: restic runs with "--no-lock" and nothing is written below the place the
person picked. The recovery key is typed by the person, goes to restic in its environment only,
is never logged or put on a command line, and is kept only after it has opened the backup.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from app.modules.backups.runner import RECOVERY_KEY_ALPHABET, RESTIC_REPO_NAME
from app.services import restic, update_restore
from app.services.database_copy import DB_DUMP_PATTERN, UNVERIFIED_SUFFIX
from app.services.local_runtime import data_root
from app.services.secret_store import SecretStoreError, store_secret

# Where the other computer's key is kept; this computer makes and shows a key of its own later.
OTHER_KEY_SECRET = "restic_password_from_other_computer"  # noqa: S105 - the name of the entry
FETCHED = "from-other-computer"  # below the data folder: database copies taken out of a backup
_COPIES_FOLDER = "db_snapshots"
_INSTALL_FOLDER = re.compile(r"(?P<computer>.+)-[0-9a-f]{6}")
_A_KEY = re.compile(rf"(?:[{RECOVERY_KEY_ALPHABET}]{{5}}-){{5}}[{RECOVERY_KEY_ALPHABET}]{{5}}")


class OtherBackupError(RuntimeError):
    """The message is for the person; it never holds the key."""


@dataclass(frozen=True)
class Copy:
    name: str
    made: datetime
    path: str  # a file on this computer, or its path inside the repository
    size: int
    snapshot: str = ""  # "" for a plain file


@dataclass(frozen=True)
class Backup:
    folder: str  # its folder in the backup place, "" for the place itself
    computer: str  # "" when the folder's name does not say
    copies: list[Copy]  # the ones that can be read without the key, newest first
    repository: str | None  # an encrypted backup there; the key shows what it holds


@dataclass(frozen=True)
class Listing:
    backups: list[Backup]
    unreadable: int  # folders that could not be looked into, for the screen to say


def find_backups(place: Path) -> Listing:
    """What the backup place holds, folder by folder. Reads names, sizes and dates only.

    One folder that may not be opened ("System Volume Information" at the top of a drive) is
    counted and passed over; only the place itself being unreadable is an error.
    """
    try:
        entries = sorted(place.iterdir())
    except OSError as exc:
        raise OtherBackupError(f"The backup folder could not be read: {exc.strerror}.") from exc
    found: list[Backup] = []
    unreadable = 0
    for folder in [place, *entries]:
        try:
            if folder != place and not folder.is_dir():
                continue
            backup = _backup_in(folder, "" if folder == place else folder.name)
        except OSError:
            unreadable += 1
            continue
        if backup:
            found.append(backup)
    return Listing(found, unreadable)


def _backup_in(folder: Path, name: str) -> Backup | None:
    copies = [
        _plain_copy(dump)
        for dump in (folder / _COPIES_FOLDER).glob(DB_DUMP_PATTERN)
        if _usable(dump.name) and dump.with_suffix(".dump.sha256").is_file()
    ]
    repository = folder / RESTIC_REPO_NAME
    opened_by_key = (repository / "config").is_file()
    if not copies and not opened_by_key:
        return None
    match = _INSTALL_FOLDER.fullmatch(name)
    return Backup(
        folder=name,
        computer=match["computer"] if match else "",
        copies=sorted(copies, key=lambda c: c.made, reverse=True),
        repository=str(repository) if opened_by_key else None,
    )


def _usable(name: str) -> bool:
    return not name.endswith(UNVERIFIED_SUFFIX)


def _plain_copy(dump: Path) -> Copy:
    found = dump.stat()
    made = datetime.fromtimestamp(found.st_mtime, UTC)
    return Copy(dump.name, made, str(dump), found.st_size)


def _as_typed(key: str) -> str:
    key = key.strip()
    return key.upper() if _A_KEY.fullmatch(key.upper()) else key  # a key of this app's making


def _env(key: str) -> dict[str, str]:
    env = dict(os.environ)
    # Only the typed key and the picked repository count: a password command wins over the typed
    # key, and a repository file clashes with "-r".
    for name in ("RESTIC_PASSWORD_FILE", "RESTIC_PASSWORD_COMMAND", "RESTIC_REPOSITORY_FILE"):
        env.pop(name, None)
    env["RESTIC_PASSWORD"] = key
    return env


def _checked(run: subprocess.CompletedProcess[str]) -> subprocess.CompletedProcess[str]:
    if run.returncode == 0:
        return run
    said = (run.stderr or run.stdout or "").strip()
    if run.returncode == 12 or "wrong password" in said:  # older restic has no code of its own
        raise OtherBackupError("This recovery key does not open the backup.")
    if run.returncode == 10:
        raise OtherBackupError("There is no encrypted backup at this place.")
    raise OtherBackupError(f"The backup could not be read: {said[-300:]}")


def open_backup(repository: str, key: str) -> list[Copy]:
    """The database copies inside an encrypted backup, newest first. Keeps the key if it opens."""
    if not restic.available():
        raise OtherBackupError("restic is needed to open this backup. Install it first.")
    key = _as_typed(key)
    if not key:
        raise OtherBackupError("Type the recovery key.")
    try:
        run = _checked(restic.find(repository, DB_DUMP_PATTERN, env=_env(key)))
        found = json.loads(run.stdout or "[]")
    except subprocess.TimeoutExpired as exc:
        raise OtherBackupError("The backup place did not answer in time. Try again.") from exc
    except ValueError as exc:
        raise OtherBackupError("restic gave an answer that could not be read.") from exc
    _keep_key(key)
    copies: dict[str, Copy] = {}
    for snapshot in found:
        for match in snapshot.get("matches", []):
            path = PurePosixPath(match["path"])
            if path.parent.name != _COPIES_FOLDER or not _usable(path.name):
                continue  # a file of the person's that only has a name like ours
            made = datetime.fromisoformat(match["mtime"])
            copies[path.name] = Copy(
                path.name, made, str(path), int(match["size"]), snapshot["snapshot"]
            )
    return sorted(copies.values(), key=lambda c: c.made, reverse=True)


def _keep_key(key: str) -> None:
    """Never as this computer's own key: that entry means versioned backups are set up here.

    An earlier key kept under this name is replaced; the person has it written down.
    """
    try:
        store_secret(OTHER_KEY_SECRET, key)
    except (SecretStoreError, OSError) as exc:
        raise OtherBackupError(f"Could not protect the recovery key: {exc}") from exc


def fetch_copy(repository: str, key: str, copy: Copy) -> Path:
    """Take one database copy and its checksum out of the encrypted backup, onto this computer."""
    keep = data_root() / FETCHED
    checksum = Path(copy.name).with_suffix(".dump.sha256").name
    inside = PurePosixPath(copy.path)
    try:
        keep.mkdir(parents=True, exist_ok=True)
        update_restore._require_room(keep, copy.size)
        with tempfile.TemporaryDirectory(dir=keep) as out:
            _checked(
                restic.restore_files(
                    repository,
                    copy.snapshot,
                    [copy.name, checksum],
                    target=out,
                    env=_env(_as_typed(key)),
                )
            )
            folder = Path(out, *inside.parent.parts[1:])
            if not (folder / copy.name).is_file() or not (folder / checksum).is_file():
                raise OtherBackupError("The copy or its checksum is not in the backup.")
            (folder / checksum).replace(keep / checksum)
            (folder / copy.name).replace(keep / copy.name)
    except subprocess.TimeoutExpired as exc:
        raise OtherBackupError("The backup place did not answer in time. Try again.") from exc
    except update_restore.UpdateRestoreError as exc:
        raise OtherBackupError(str(exc)) from exc
    except OSError as exc:
        raise OtherBackupError(f"The copy could not be written: {exc.strerror}.") from exc
    return keep / copy.name
