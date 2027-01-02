"""The restore drill: get some files and the database back out of the backup and compare them.

Only the app's own copies are written and removed, in its scratch folder. No live file, database or
backup is changed. File names go to no log: a damaged file is recorded by its id.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import shutil
import stat
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.modules.backups.earlier import holds_sealed_originals
from app.modules.backups.runner import (
    BUSY_MESSAGE,
    BackupBusy,
    backup_excluded_dirs,
    backup_run_slot,
    build_restic_env,
    collect_backup_folders,
    effective_restic_repository,
    get_install,
    is_cloud_target,
)
from app.modules.backups.verified import UNREACHABLE_MARKS, finds_damage
from app.services import long_run, restic
from app.services.hashing import compute_sha256, is_online_only, openable_path
from app.services.local_runtime import (
    RESTORE_CHECK_PREFIX,
    LocalRuntimeError,
    data_root,
    drop_check_databases,
    read_check_database,
    restore_dump_to_check_database,
)
from app.services.storage_places import get_backup_target, is_inside
from app.services.workload import load_settings, on_battery

SCRATCH = "restore_check"
SAMPLE = 20  # files judged
ENOUGH = 10  # fewer judged say nothing
MAX_FILE = 100 * 1024**2
MAX_TOTAL = 500 * 1024**2
SPARE = 200 * 1024**2
SEALED = (".age", ".sldvlt")  # vault files: their content is not what a record says
SAME_TIME = 2.0  # seconds; some drives store times in steps of two

GOOD, CHANGED, DAMAGED = "good", "changed", "damaged"


class CouldNot(Exception):
    """The drill could not be done. Says nothing about the backup. The message is for the person."""


@dataclass(frozen=True)
class Record:
    """What the app knew of a file when the backup was made."""

    asset_id: str
    path: str
    sha256: str
    size: int
    modified: datetime | None


def scratch_root() -> Path:
    return data_root() / SCRATCH


def _is_junction(path: Path) -> bool:
    """A Windows folder link. Python 3.11 has no `os.path.isjunction`, and walking into one
    would remove what it points to."""
    if isjunction := getattr(os.path, "isjunction", None):
        return isjunction(path)
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag != 0 and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def scratch_is_ours() -> bool:
    """The scratch folder is really where it says, not a link or junction to somewhere else."""
    expected = os.path.join(os.path.realpath(data_root()), SCRATCH)
    return os.path.normcase(os.path.realpath(scratch_root())) == os.path.normcase(expected)


def _remove(path: str, is_folder: bool) -> None:
    """Remove one of the drill's own copies; a restored file can be read-only on Windows."""
    for attempt in (1, 2):
        try:
            os.rmdir(path) if is_folder else os.unlink(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 2:
                return  # what stays is found by clear_scratch and reported
            with contextlib.suppress(OSError):
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)


def _empty(folder: str) -> None:
    try:
        with os.scandir(folder) as entries:
            found = list(entries)
    except OSError:
        return
    for entry in found:
        if _is_junction(Path(entry.path)):
            _remove(entry.path, True)  # removes the junction, not what it points to
        elif entry.is_dir(follow_symlinks=False):
            _empty(entry.path)
            _remove(entry.path, True)
        else:
            _remove(entry.path, False)


def has_left_overs() -> bool:
    root = scratch_root()
    try:
        return root.is_dir() and next(os.scandir(root), None) is not None
    except OSError:
        return False


def clear_scratch() -> bool:
    """Remove the drill's own copies, after any run and at start. Links are not followed.

    False when something could not be removed. Paths are walked in their long form: a restored
    file sits under its whole original path, often over 260 characters.
    """
    root = scratch_root()
    if not root.is_dir() or not scratch_is_ours():
        return True
    long_root = str(openable_path(root, always=True))
    _empty(long_root)
    try:
        with os.scandir(long_root) as entries:
            return next(entries, None) is None
    except OSError:
        return False


def literal_pattern(path: str) -> str:
    """A path as a restic --include that matches only itself."""
    special = {"[": "[[]", "*": "[*]", "?": "[?]"}
    if os.sep == "/":
        special["\\"] = "\\\\"  # on Windows a backslash separates folders and cannot escape
    return "".join(special.get(char, char) for char in path)


def snapshot_path(path: str) -> str:
    """How restic names a file inside a snapshot: C:\\a\\b is /C/a/b."""
    parts = PurePath(path).parts
    drive = PurePath(path).drive.rstrip(":")
    return "/" + "/".join(([drive] if drive else []) + list(parts[1:]))


def _near(a: float, b: datetime | None) -> bool:
    return b is not None and abs(a - b.timestamp()) <= SAME_TIME


def judge(record: Record, copy: Path | None, missing_is_damage: bool = True) -> str:
    """Good, changed since the backup, or damaged.

    Damaged only where the bytes differ under an unchanged date and size, or a file that is still
    as it was recorded is not in a backup that says it holds it.
    """
    live = openable_path(record.path)
    try:
        now = live.stat()
    except OSError:
        now = None
    as_recorded = (
        now is not None and now.st_size == record.size and _near(now.st_mtime, record.modified)
    )
    if copy is None:
        return DAMAGED if missing_is_damage and as_recorded else CHANGED
    found = compute_sha256(copy)
    if found is None:
        raise CouldNot("A test copy could not be read on this computer.")
    if found == record.sha256:
        return GOOD
    if now is not None:
        current = compute_sha256(live)
        if current is None:
            return CHANGED  # open in another program: nothing can be said
        if found == current:
            return GOOD  # saved shortly before the backup and not read again yet
    there = copy.stat()
    if there.st_size == record.size and _near(there.st_mtime, record.modified):
        return DAMAGED
    if (
        now is not None
        and there.st_size == now.st_size
        and abs(there.st_mtime - now.st_mtime) <= SAME_TIME
    ):
        return DAMAGED
    return CHANGED


# What `restic restore` 0.16 prints for one file whose stored data is broken.
RESTORE_DAMAGE = (
    "ciphertext verification failed",
    "unexpected eof",
    "streampack",
    "not found in the index",
)


def restore_damage(output: str) -> set[str]:
    """The snapshot paths `restic restore` could not get back because what is stored is broken."""
    broken = set()
    for line in output.splitlines():
        head, _, rest = line.partition("ignoring error for ")
        if head or not rest:
            continue
        path, _, error = rest.partition(": ")
        if os.sep == "\\":
            path = path.replace("\\", "/")  # restic on Windows joins them this way
        text = error.lower()
        if any(mark in text for mark in RESTORE_DAMAGE) and not any(
            mark in text for mark in UNREACHABLE_MARKS
        ):
            broken.add(path)
    return broken


# ------------------------------------------------------------------ what this run says it covered
def _left_out(relative: PurePath, folder: dict[str, Any]) -> bool:
    names = set(backup_excluded_dirs())
    whole = Path(folder["path"], relative)
    if any(holds_sealed_originals(p.parent, p.name) for p in whole.parents):
        return True
    if names.intersection(relative.parts[:-1]):
        return True
    low = relative.as_posix().casefold()
    return any(low.startswith(k.strip("/").casefold() + "/") for k in folder.get("exclude") or [])


def covered_folders(details: dict[str, Any], folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The backup folders this run copied, each with its plain copy's place (None: in restic)."""
    reports = details.get("projects") or {}
    sent = (details.get("restic") or details).get("paths") or []
    found = []
    for folder in folders:
        if folder.get("left_out"):
            continue
        report = reports.get(folder["name"]) or {}
        if report.get("status") == "ok" and report.get("dest"):
            found.append({**folder, "copy": report["dest"]})
        elif (not reports or report.get("status") == "ok") and any(
            is_inside(Path(folder["path"]), Path(path)) for path in sent
        ):
            found.append({**folder, "copy": None})
    return found


def _place_of(path: str, folders: list[dict[str, Any]]) -> tuple[dict[str, Any], PurePath] | None:
    """The innermost covered folder holding this file, and the file's path inside it."""
    for folder in sorted(folders, key=lambda f: len(f["path"]), reverse=True):
        try:
            relative = PurePath(path).relative_to(folder["path"])
        except ValueError:
            continue
        return None if _left_out(relative, folder) else (folder, relative)
    return None


def _usable(record: Record) -> bool:
    """Worth getting back: not sealed, not only online (reading it would download it)."""
    if record.path.lower().endswith(SEALED) or record.size > MAX_FILE:
        return False
    try:
        return not is_online_only(openable_path(record.path).stat())
    except OSError:
        return True  # moved or removed since: judged as such


# ------------------------------------------------------------------------------------- records
_FROM_DUMP = (
    "select id::text, full_path, sha256, size_bytes, file_modified_at from assets "
    "where sha256 is not null and status::text not in ('MISSING', 'QUARANTINED')"
)


def check_database(dump: Path) -> list[Record]:
    """Restore the dump into a throwaway database and read what it says about the files."""
    records: list[Record] = []

    def read(name: str) -> None:
        records.extend(Record(*row) for row in read_check_database(name, _FROM_DUMP))

    restore_dump_to_check_database(dump, f"{RESTORE_CHECK_PREFIX}{uuid.uuid4().hex[:12]}", read)
    return records


async def _live_records(db: AsyncSession, before: datetime) -> list[Record]:
    """Without a database copy to read: files the app already knew well before the backup."""
    rows = await db.execute(
        select(
            Asset.id, Asset.full_path, Asset.sha256, Asset.size_bytes, Asset.file_modified_at
        ).where(
            Asset.sha256.is_not(None),
            Asset.status.not_in((AssetStatus.MISSING, AssetStatus.QUARANTINED)),
            Asset.created_at < before,
            Asset.file_modified_at < before,
        )
    )
    return [
        Record(str(row.id), row.full_path, str(row.sha256), row.size_bytes, row.file_modified_at)
        for row in rows
    ]


# ------------------------------------------------------------------------------ getting copies
@dataclass(frozen=True)
class Item:
    record: Record
    source: Path  # the plain copy, or the live path restic knows the file by
    holder: str | None  # the backup folder of a plain copy


@dataclass(frozen=True)
class Got:
    copy: Path | None
    broken: bool = False  # restic itself says what it stored is broken


def _there(folder: str) -> None:
    if not os.path.isdir(openable_path(folder, always=True)):
        raise CouldNot("The backup folder is not there. Is its drive connected?")


def _fetch_plain(items: Sequence[Item], into: Path) -> list[Got]:
    got: list[Got] = []
    for number, item in enumerate(items):
        target = into / f"{number}{item.source.suffix}"
        try:
            shutil.copy2(openable_path(item.source), target)
            got.append(Got(target))
        except FileNotFoundError:
            _there(item.holder or "")  # a drive pulled out looks like this too
            got.append(Got(None))
        except OSError as exc:  # no access
            raise CouldNot(f"The backup could not be read: {exc.strerror}.") from exc
    return got


def _place_is_there(repository: str) -> None:
    """A repository on a drive that was pulled out reads like missing data."""
    if ":" not in repository[2:] and not Path(repository, "config").is_file():
        raise CouldNot("The backup place is not there. Is its drive connected?")


def _fetch_restic(items: Sequence[Item], into: Path, repository: str, snapshot: str) -> list[Got]:
    names = [snapshot_path(item.record.path) for item in items]
    try:
        proc = restic.restore_files(
            repository,
            snapshot,
            [literal_pattern(name) for name in names],
            target=str(into),
            env=build_restic_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if long_run.closing():
            raise
        raise CouldNot("restic could not get the files back in time.") from exc
    broken: set[str] = set()
    if proc.returncode != 0:
        output = f"{proc.stdout}\n{proc.stderr}"
        _place_is_there(repository)
        broken = restore_damage(output)
        if broken - set(names):
            # restic named a broken file in words that match none asked for (it hides the
            # password wherever it occurs, also inside a path): ask for one file at a time.
            if len(names) > 1:
                return [
                    got
                    for item in items
                    for got in _fetch_restic([item], into, repository, snapshot)
                ]
            broken = set(names)
        if not broken and not finds_damage(output):
            raise CouldNot("restic could not open the backup. Is its drive or place there?")
    got = []
    for name in names:
        path = openable_path(into / name.lstrip("/"), always=True)
        got.append(Got(path if path.is_file() else None, name in broken))
    return got


def _room_for(size: int) -> None:
    if shutil.disk_usage(scratch_root()).free < size + SPARE:
        raise CouldNot("There is not enough free space for the test copies.")


@dataclass
class Sample:
    counts: dict[str, int]
    damaged: list[str]  # asset ids
    unsettled: int  # files found damaged before that could not be compared this time


def _sample(
    pool: list[Item],
    repository: str | None,
    snapshot: str | None,
    earlier: set[str],
    missing_is_damage: bool,
) -> Sample:
    """Judge the files found damaged before, then others, up to SAMPLE in all."""
    result = Sample({GOOD: 0, CHANGED: 0, DAMAGED: 0}, [], 0)
    counts = result.counts
    first = [item for item in pool if item.record.asset_id in earlier]
    rest = [item for item in pool if item.record.asset_id not in earlier]
    total = 0
    run = scratch_root() / uuid.uuid4().hex

    def fetch(batch: list[Item]) -> list[Got]:
        into = run / uuid.uuid4().hex
        into.mkdir(parents=True)
        _room_for(sum(item.record.size for item in batch))
        if repository is None:
            return _fetch_plain(batch, into)
        return _fetch_restic(batch, into, repository, snapshot or "latest")

    def verdict(item: Item, got: Got) -> str:
        if got.broken:
            return DAMAGED
        return judge(item.record, got.copy, missing_is_damage)

    def look_at(batch: list[Item]) -> None:
        for item, got in zip(batch, fetch(batch), strict=True):
            found = verdict(item, got)
            if found == DAMAGED:  # only when the same file fails again, got back anew
                found = verdict(item, fetch([item])[0])
            counts[found] += 1
            if found == DAMAGED:
                result.damaged.append(item.record.asset_id)
            elif found != GOOD and item.record.asset_id in earlier:
                result.unsettled += 1
        clear_scratch()

    if first:
        look_at(first)
    while rest and counts[GOOD] + counts[DAMAGED] < SAMPLE:
        if long_run.closing():
            raise long_run.Ended(long_run.CLOSING)
        batch: list[Item] = []
        while rest and len(batch) < SAMPLE - counts[GOOD] - counts[DAMAGED]:
            item = rest.pop()
            if total + item.record.size <= MAX_TOTAL and _usable(item.record):
                batch.append(item)
                total += item.record.size
        if not batch:
            break
        look_at(batch)
    return result


# --------------------------------------------------------------------------------------- run
async def _refuse_bad_scratch(db: AsyncSession) -> None:
    scratch = scratch_root()
    for root in (await db.scalars(select(WatchedRoot))).all():
        watched = Path(root.root_path)
        if is_inside(scratch, watched) or is_inside(watched, scratch):
            raise CouldNot("The app's data folder is inside a watched folder.")
    if scratch.exists() and not scratch_is_ours():
        raise CouldNot("The test folder is a link to another place, so no copy is made there.")
    if await asyncio.to_thread(is_cloud_target, str(scratch)):
        raise CouldNot(
            "The app's data folder is synced to a cloud drive, so no copy is made there."
        )


async def _latest_backup(db: AsyncSession) -> AuditLog:
    logs = await db.scalars(
        select(AuditLog)
        .where(AuditLog.action_type.in_(("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT")))
        .order_by(AuditLog.created_at.desc())
        .limit(30)
    )
    for log in logs:
        details = log.details or {}
        statuses = (details.get("status"), (details.get("restic") or {}).get("status"))
        if details.get("status") in ("ok", "partial") and "incomplete" not in statuses:
            return log
    raise CouldNot("There is no complete backup to test yet.")


def backup_place(log: AuditLog) -> str | None:
    """Where a run put its copies, named the way `verified` names it."""
    details = log.details or {}
    part = details if log.action_type == "RESTIC_SNAPSHOT" else details.get("restic") or {}
    return part.get("repository") or log.dest_path


async def _damaged_before(db: AsyncSession, place: str | None) -> set[str]:
    """Files found damaged at this place since a drill last passed there."""
    logs = await db.scalars(
        select(AuditLog)
        .where(AuditLog.action_type == "RESTORE_TEST", AuditLog.source_path == place)
        .order_by(AuditLog.created_at.desc())
    )
    found: set[str] = set()
    for log in logs:
        details = log.details or {}
        if details.get("kind") != "drill":
            continue
        if details.get("passed"):
            break
        found.update(details.get("damaged_assets") or [])
    return found


async def _drill(db: AsyncSession, log: AuditLog) -> dict[str, Any]:
    details = log.details or {}
    database: dict[str, Any] = {"ok": None, "detail": "This backup holds no database copy."}
    records: list[Record] | None = None
    dump_path = (details.get("database") or {}).get("dump_path")
    dump_damaged = False
    if dump_path and await asyncio.to_thread(Path(dump_path).is_file):
        recorded = (details.get("database") or {}).get("sha256")
        now = await asyncio.to_thread(compute_sha256, Path(dump_path)) if recorded else None
        if recorded and now is None:
            raise CouldNot("The database copy could not be read.")
        if recorded and now != recorded:
            dump_damaged = True
            database = {"ok": False, "detail": "The database copy has changed since it was made."}
        else:
            try:
                records = await asyncio.to_thread(check_database, Path(dump_path))
                database = {"ok": True, "detail": "The database copy restores."}
            except LocalRuntimeError as exc:
                database = {"ok": False, "detail": str(exc)[:300]}
    if records is None:
        records = await _live_records(
            db, log.created_at - timedelta(seconds=long_run.LIMIT_SECONDS)
        )

    folders = covered_folders(details, await collect_backup_folders(db))
    snapshot = (details.get("summary") or {}).get("snapshot_id")
    repository = None
    if snapshot:
        repository = effective_restic_repository(await get_backup_target(db), await get_install(db))
        if not repository or not restic.available():
            raise CouldNot("restic or its backup place is not set up on this computer.")
    pool: list[Item] = []
    for record in records:
        place = _place_of(record.path, folders)
        if place is None or (place[0]["copy"] is None) != bool(snapshot):
            continue
        folder, relative = place
        source = Path(folder["copy"] or folder["path"]) / relative
        pool.append(Item(record, source, folder["copy"]))
    for folder in folders:
        if folder["copy"]:
            await asyncio.to_thread(_there, folder["copy"])
    random.shuffle(pool)
    earlier = await _damaged_before(db, backup_place(log))
    await db.commit()  # no database connection is held while files are copied

    # A file that moved keeps its old dates: without the dump of that run, or after a run that
    # left something out, a file that is not there proves nothing.
    missing_counts = database["ok"] is True and details.get("status") == "ok"
    enough = max(1, min(ENOUGH, len(pool)))  # a small backup: judging all of it is enough
    sample = await asyncio.to_thread(_sample, pool, repository, snapshot, earlier, missing_counts)
    counts, damaged = sample.counts, sample.damaged
    bad = bool(damaged) or dump_damaged
    judged = counts[GOOD] + counts[DAMAGED]
    reason = None
    if bad:
        reason = (
            "Damage was found. Keep this copy. Make the next backup into a new, empty folder, "
            "then test again."
        )
    elif database["ok"] is False:
        reason = database["detail"]
    elif sample.unsettled:
        reason = "A file found damaged before could not be compared. Test again after a backup."
    elif judged < enough:
        reason = f"Only {judged} files could be compared: not enough to say."
    return {
        "passed": reason is None,
        "damaged": bad,
        "reason": reason,
        "files": counts,
        "damaged_assets": damaged,
        "database": database,
    }


def _left_behind(report: dict[str, Any], cleared: bool) -> dict[str, Any]:
    """Say so when test copies stayed: they are readable copies of backed-up files."""
    if not cleared:
        report["left_over"] = (
            f"Some test copies could not be removed. They are in {scratch_root()}."
        )
    return report


async def run_drill(db: AsyncSession) -> dict[str, Any]:
    """One drill of the newest complete backup, recorded as a restore test.

    Never on battery, whatever the work settings say. `could_not` and `waiting` record nothing:
    the last real result stays.
    """
    if on_battery():
        return {"waiting": "battery"}
    if (await load_settings(db)).paused:
        return {"waiting": "paused"}
    cleared = True
    try:
        async with backup_run_slot():
            try:
                await _refuse_bad_scratch(db)
                scratch_root().mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(clear_scratch)
                await asyncio.to_thread(drop_check_databases)
                log = await _latest_backup(db)
                log_id, place = log.id, backup_place(log)
                report = await _drill(db, log)
            finally:
                cleared = await asyncio.to_thread(clear_scratch)
    except BackupBusy:
        return {"waiting": BUSY_MESSAGE}
    except long_run.Ended:
        return _left_behind({"waiting": "closing"}, cleared)
    except (CouldNot, LocalRuntimeError) as exc:
        return _left_behind({"could_not": str(exc)}, cleared)
    except OSError as exc:
        return _left_behind({"could_not": f"A folder could not be used: {exc.strerror}."}, cleared)
    _left_behind(report, cleared)

    report["tested_at"] = datetime.now(UTC).isoformat()
    record = {"kind": "drill", "snapshot_id": str(log_id), **report}
    db.add(
        AuditLog(
            action_type="RESTORE_TEST",
            source_path=place,
            dest_path=None,
            details=record,
            reversible=False,
        )
    )
    await db.commit()
    return record
