"""The verified database copy. Core: it also runs before a data move and a relocation."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.move_state import sync_folder
from app.services.hashing import compute_sha256
from app.services.local_runtime import (
    data_root,
    db_params,
    pg_dump_command,
    pg_restore_list_command,
)

DB_CONTAINER = ""  # legacy parameter kept for pg_dump_command/pg_restore_list_command signatures
DB_DUMP_PATTERN = "solid_engine_*.dump"
# A dump carries this name until it has verified, so one that did not (or was cut off) is never
# mistaken for a good copy. DB_DUMP_PATTERN still matches it.
UNVERIFIED_SUFFIX = ".unverified.dump"
# Copies made before an update changes the database. Their own folder, so that the daily backups
# neither count nor prune them; one folder inside it per database version the update started from.
UPDATE_COPIES = "before-update"
UPDATE_COPIES_KEPT = 3
_SPARE_BYTES = 200 * 1024**2
# Seconds for the dump, and again for reading it back. The copy before an update gets much longer:
# if it is cut off the app cannot start, however large the database or slow the drive.
_DUMP_TIMEOUT = 300
UPDATE_COPY_TIMEOUT = 3600


class CopyFailed(RuntimeError):
    """No verified copy of the database could be made."""


def update_copies_dir() -> Path:
    return data_root() / UPDATE_COPIES


def update_copies() -> list[Path]:
    """The verified copies made before updates, newest first. They hold private data."""
    found = update_copies_dir().glob(f"*/db_snapshots/{DB_DUMP_PATTERN}")
    good = [d for d in found if not d.name.endswith(UNVERIFIED_SUFFIX)]
    return sorted(good, key=lambda d: d.stat().st_mtime, reverse=True)


def copy_before_update(
    started_from: str, database_bytes: int, *, prove: Callable[[Path], None] | None = None
) -> Path:
    """A verified copy of the live database, before something changes it. Raises CopyFailed.

    A second try of the same update replaces its copy, so failing tries never push out the
    copies of earlier updates. The newest UPDATE_COPIES_KEPT versions are kept.

    `prove` is a further check of the new copy. Until it has passed, nothing older is removed;
    a copy that fails it is renamed so that it never counts.
    """
    folder = update_copies_dir()
    needed = database_bytes + _SPARE_BYTES
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free < needed:
            raise CopyFailed(
                f"Not enough free space: about {needed / 1024**2:.0f} MB is needed in {folder}."
            )
        result = backup_postgres_db(
            folder / started_from,
            keep_latest=1 if prove is None else 10**6,
            timeout=UPDATE_COPY_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise CopyFailed(
            f"Copying the database took longer than {UPDATE_COPY_TIMEOUT // 60} minutes and was "
            f"stopped. Check that the drive holding {folder} is healthy and not busy."
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise CopyFailed(str(exc)) from exc
    if result["status"] != "ok":
        raise CopyFailed(result.get("error") or result.get("verify_detail") or "no reason given")
    made = Path(result["dump_path"])
    if prove is not None:
        try:
            prove(made)
        except BaseException:
            _mark_unproven(made)
            raise
        earlier = [d for d in made.parent.glob(DB_DUMP_PATTERN) if d != made]
        _delete_dumps([d for d in earlier if not d.name.endswith(UNVERIFIED_SUFFIX)])
        prune_unverified(made.parent)
    for old in update_copies()[UPDATE_COPIES_KEPT:]:
        _delete_dumps([old])  # our own redundant database copies, never a user file
    return made


def _mark_unproven(dump: Path) -> None:
    unproven = dump.with_name(dump.name.removesuffix(".dump") + UNVERIFIED_SUFFIX)
    with contextlib.suppress(OSError):
        dump.replace(unproven)
        dump.with_suffix(".dump.sha256").unlink(missing_ok=True)  # named the old file


def prune_old_snapshots(snapshot_dir: Path, keep_latest: int = 14) -> list[str]:
    """Delete .dump snapshots (and their .sha256) beyond the newest keep_latest verified ones.

    Unverified dumps do not count towards keep_latest; only the newest of them is kept. These are
    the app's own redundant database copies, not user files, so the zero-hard-delete rule (user
    files, quarantine, vault) does not apply. Callers must only prune after the newest dump has
    been verified.
    """
    good = [d for d in _newest_first(snapshot_dir) if not d.name.endswith(UNVERIFIED_SUFFIX)]
    keep = max(keep_latest, 1)  # the newest good copy is never removed
    return _delete_dumps(good[keep:]) + prune_unverified(snapshot_dir)


def prune_unverified(snapshot_dir: Path) -> list[str]:
    """Delete every unverified dump but the newest, so failing checks do not fill the disk."""
    return _delete_dumps(
        [d for d in _newest_first(snapshot_dir) if d.name.endswith(UNVERIFIED_SUFFIX)][1:]
    )


def _newest_first(snapshot_dir: Path) -> list[Path]:
    return sorted(snapshot_dir.glob(DB_DUMP_PATTERN), key=lambda p: p.stat().st_mtime, reverse=True)


def _delete_dumps(dumps: list[Path]) -> list[str]:
    for old_dump in dumps:
        old_dump.unlink(missing_ok=True)
        old_dump.with_suffix(".dump.sha256").unlink(missing_ok=True)
    return [d.name for d in dumps]


def pg_restore_list(dump_path: Path, timeout: int = _DUMP_TIMEOUT) -> tuple[bool, str]:
    """Ask pg_restore to read the archive's table of contents (does not touch any database)."""
    cmd = pg_restore_list_command(DB_CONTAINER)
    if cmd is None:
        return (
            False,
            "pg_restore is not available. Install the local database extra or PostgreSQL client tools.",
        )
    with dump_path.open("rb") as fh:
        proc = subprocess.run(cmd, check=False, stdin=fh, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        return False, (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
    entries = sum(
        1
        for line in proc.stdout.decode("utf-8", "replace").splitlines()
        if line and line[0].isdigit()
    )
    return True, f"Archive readable: {entries} restore entries."


def backup_postgres_db(
    target_dir: str | Path,
    *,
    container_name: str = DB_CONTAINER,
    pg_user: str | None = None,
    pg_db: str | None = None,
    keep_latest: int = 14,
    timeout: int = _DUMP_TIMEOUT,
) -> dict[str, Any]:
    """Create a PostgreSQL custom-format dump, verify it, and only then delete older dumps."""
    # Default to the database the app is actually connected to (DATABASE_URL).
    params = db_params()
    user = pg_user or str(params["user"])
    dbname = pg_db or str(params["database"])
    snap_dir = Path(target_dir).expanduser().resolve() / "db_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    dump_path = snap_dir / f"solid_engine_{stamp}{UNVERIFIED_SUFFIX}"

    command = pg_dump_command(user, dbname, container_name)
    if command is None:
        return {
            "status": "failed",
            "error": "pg_dump is not available. Install the local database extra or PostgreSQL client tools.",
        }
    cmd, env = command
    try:
        result = dump_and_verify(cmd, env, dump_path, timeout)
    except BaseException:
        # Our own half-made copy, never a user asset.
        with contextlib.suppress(OSError):
            _delete_dumps([dump_path])
        raise
    if result["status"] == "ok":
        result["pruned_old_dumps"] = prune_old_snapshots(snap_dir, keep_latest=keep_latest)
    elif result["status"] == "warning":
        result["pruned_old_dumps"] = prune_unverified(snap_dir)
    return result


def _flush(path: Path) -> None:
    with path.open("rb+") as handle:
        os.fsync(handle.fileno())


def dump_and_verify(
    cmd: list[str], env: dict[str, str] | None, dump_path: Path, timeout: int
) -> dict[str, Any]:
    with dump_path.open("wb") as out_f:
        proc = subprocess.run(
            cmd, check=False, stdout=out_f, stderr=subprocess.PIPE, timeout=timeout, env=env
        )

    if proc.returncode != 0 or not dump_path.exists() or dump_path.stat().st_size == 0:
        dump_path.unlink(missing_ok=True)  # our own half-written file, never a user asset
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return {"status": "failed", "error": err or f"pg_dump exited with code {proc.returncode}"}

    sha = compute_sha256(dump_path)
    verified, verify_detail = (
        pg_restore_list(dump_path, timeout) if sha else (False, "Hash not written.")
    )
    if verified:
        try:
            _flush(dump_path)  # older copies are removed on the strength of this one
        except OSError:
            verified, verify_detail = False, "The drive could not confirm that the copy is saved."
    if verified:
        good_path = dump_path.with_name(dump_path.name.replace(UNVERIFIED_SUFFIX, ".dump"))
        dump_path = dump_path.replace(good_path)
        with contextlib.suppress(OSError):  # the content is on the disk; this is its new name
            sync_folder(dump_path.parent)
    if sha:
        dump_path.with_suffix(".dump.sha256").write_text(
            f"{sha}  {dump_path.name}\n", encoding="utf-8"
        )
    result: dict[str, Any] = {
        "status": "ok",
        "dump_path": str(dump_path),
        "size_bytes": dump_path.stat().st_size,
        "sha256": sha,
        "verified": verified,
        "verify_detail": verify_detail,
        "pruned_old_dumps": [],
    }
    if not verified:
        # Keep every older dump: the new one cannot be trusted yet.
        result["status"] = "warning"
    return result
