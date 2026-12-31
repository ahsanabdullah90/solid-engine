"""Where files live: which drive and folder each known file was last seen in.

Built from the database only: no drive is read, asked or woken. Names and places, sizes,
hashes and dates, never text, summaries, categories or full paths. Every fact carries its
date. A map written to a file is not encrypted, so private folders and private files are
left out unless the person ticks them for that one export.

The file is gzip JSON Lines: a head, then each watched folder followed by its files, so the
reading side can check limits while it unpacks.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import uuid
from collections import Counter
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    LinkTargetType,
    WatchedRoot,
    utcnow,
)
from app.db.models_map import FileMap, FileMapEntry
from app.db.models_system import StorageVolume
from app.services import settings_file
from app.services.privacy import detect_sensitivity, private_category_ids
from app.services.storage_volumes import volume_for_path

FORMAT = 1
MAX_ENTRIES = 500_000
MAX_UNPACKED = 300_000_000  # bytes
BATCH = 2000
MAX_PATH = 2000
MAX_LINE = 20_000  # bytes, one entry
DATE_MIN = datetime(1601, 1, 1, tzinfo=UTC)  # where Windows file dates start
DATE_MAX = datetime(2200, 1, 1, tzinfo=UTC)
# What no map can carry in a name.
_UNWRITABLE = re.compile("[\x00-\x1f\x7f\ud800-\udfff]")
SUFFIX = ".jsonl.gz"
# Set aside and archived records are not files that live somewhere.
_NOT_IN_A_MAP = (AssetStatus.ARCHIVED, AssetStatus.QUARANTINED)
SEARCH_LIMIT = 100


def _date(value: datetime | None) -> str | None:
    """None also for a date no map can carry, so reading never refuses what was written here."""
    if not value or not DATE_MIN <= value <= DATE_MAX:
        return None
    return value.isoformat(timespec="seconds")


@lru_cache(maxsize=1024)
def _normal(path: str) -> str:
    """`str(Path(path))`, worked out once: each file and folder is asked about several times."""
    return str(Path(path))


def _key(path: str) -> str:
    """A path as text that compares the way `Path` does on this computer."""
    return os.path.normcase(_normal(path))


def _prefix(folder: str) -> str:
    """What the key of everything inside a folder starts with."""
    return _key(folder).rstrip(os.sep) + os.sep


def _inside(path: str, root: str) -> str | None:
    # Text, not `Path.is_relative_to`: 100,000 files against 20 folders took half a minute.
    text, prefix = _normal(path), _prefix(root)
    if _key(path) == _key(root):
        return "."
    if not _key(path).startswith(prefix):
        return None
    # Cut by the folder as written: a few letters change length when lower-cased.
    return text[len(_normal(root).rstrip(os.sep)) + 1 :].replace(os.sep, "/")


async def _drives(db: AsyncSession) -> tuple[dict[str, StorageVolume], list[str]]:
    """The last stored state of each drive letter or mount; nothing is asked of a drive here."""
    volumes = {v.mount_point: v for v in (await db.scalars(select(StorageVolume))).all()}
    return volumes, list(volumes)


def _drive(root: WatchedRoot, volumes: dict[str, StorageVolume], mounts: list[str]) -> dict:
    """The disk the folder was last recognised on, not whatever now has its letter."""
    mount = volume_for_path(root.root_path, mounts)
    volume = volumes.get(mount) if mount else None
    same = bool(root.drive_serial and volume and volume.serial == root.drive_serial)
    connected: bool | None = None
    if root.drive_serial and volume:
        if not volume.is_online:
            connected = False
        elif volume.serial:
            connected = same
    seen = volume.last_seen_at if volume and same else root.last_reconciled_at
    return {
        "drive": root.drive_label if root.drive_serial else None,
        "kind": volume.kind.value if volume and same else None,
        "connected": connected,
        "seen": seen if root.drive_serial else None,
    }


class _Privacy:
    """The one judgement of what is private, for the export and the search alike."""

    def __init__(self, roots: list[WatchedRoot], by_category: set[uuid.UUID]) -> None:
        self.folders = [
            (r.id, _key(r.root_path), _prefix(r.root_path))
            for r in roots
            if r.local_only or r.is_intake
        ]
        self.by_category = by_category

    def holders(self, root: WatchedRoot, path: str) -> set[uuid.UUID]:
        """The private folders that hold the file: its own, and any it lies inside."""
        file = _key(path)
        return {
            i
            for i, folder, prefix in self.folders
            if i == root.id or file.startswith(prefix) or file == folder
        }

    def by_content(self, row: Any, inside: str | None) -> bool:
        return (
            bool(row.private_found)
            or row.id in self.by_category
            or detect_sensitivity(inside or row.filename, row.filename, "", False)
        )


async def _privacy(db: AsyncSession, roots: list[WatchedRoot]) -> _Privacy:
    categories = await private_category_ids(db)
    linked = await db.scalars(
        select(AssetLink.asset_id).where(
            AssetLink.target_type == LinkTargetType.CATEGORY,
            AssetLink.target_id.in_(categories),
        )
    )
    return _Privacy(roots, set(linked))


class _Out:
    """The open file, and how much went into it."""

    def __init__(self, file: gzip.GzipFile) -> None:
        self.file = file
        self.entries = 0
        self.size = 0

    def fits(self, line: bytes) -> bool:
        return self.entries < MAX_ENTRIES and self.size + len(line) <= MAX_UNPACKED

    async def write(self, lines: list[bytes]) -> None:
        if lines:
            await asyncio.to_thread(self.file.write, b"".join(lines))


def _line(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
        + b"\n"
    )


async def export(
    db: AsyncSession,
    folder: Path,
    private_folders: set[uuid.UUID],
    private_files: bool,
) -> dict[str, Any]:
    """Write one new map file into `folder` (already checked). This computer's records only."""
    roots = list((await db.scalars(select(WatchedRoot).order_by(WatchedRoot.name))).all())
    stem = f"solid-engine-map-{settings_file.pc_name()}-{utcnow().date().isoformat()}"
    part = settings_file.new_part(folder, stem, SUFFIX)
    left: Counter[str] = Counter()
    try:
        with part.open("xb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as packed:
                out = _Out(packed)
                await _write(db, out, roots, private_folders, private_files, left)
            raw.flush()
            await asyncio.to_thread(os.fsync, raw.fileno())
        path = await asyncio.to_thread(settings_file.keep, part, folder, stem, SUFFIX)
    except OSError as exc:
        raise settings_file.could_not_write(exc) from exc
    finally:
        part.unlink(missing_ok=True)  # our own half or spare file
    return {"path": str(path), "files": out.entries, "left_out": dict(left)}


def _judge(
    rows: Any,
    root: WatchedRoot,
    privacy: _Privacy,
    ticked: set[uuid.UUID],
    private_files: bool,
    unsafe_name: bool,
    left: Counter[str],
) -> list[bytes]:
    """The lines a batch of records gives. Run in a thread: the checks are many."""
    lines = []
    for row in rows:
        inside = _inside(row.full_path, root.root_path)
        holders = privacy.holders(root, row.full_path)
        if not holders <= ticked:
            left["private_folder"] += 1
            continue
        by_content = privacy.by_content(row, inside)
        if by_content and not private_files:
            left["private_file"] += 1
            continue
        if (
            unsafe_name
            or inside is None
            or len(inside) > MAX_PATH
            or _UNWRITABLE.search(inside)
            or settings_file.unsafe(inside)
        ):
            left["unsafe_name"] += 1
            continue
        lines.append(
            _line(
                {
                    "f": inside,
                    "size": row.size_bytes,
                    "sha256": row.sha256,
                    "modified": _date(row.file_modified_at),
                    "missing_since": _date(row.missing_since)
                    if row.status == AssetStatus.MISSING
                    else None,
                    "seen": _date(row.last_seen_at),
                    "private": bool(holders) or by_content,
                }
            )
        )
    return lines


async def _write(
    db: AsyncSession,
    out: _Out,
    roots: list[WatchedRoot],
    private_folders: set[uuid.UUID],
    private_files: bool,
    left: Counter[str],
) -> None:
    volumes, mounts = await _drives(db)
    privacy = await _privacy(db, roots)
    pc = settings_file.pc_name()
    await out.write([_line({"solid_engine_map": FORMAT, "pc": pc, "written": _date(utcnow())})])

    for root in roots:
        in_root = Asset.root_id == root.id, Asset.status.not_in(_NOT_IN_A_MAP)
        unsafe_name = settings_file.unsafe(root.name)
        drive = _drive(root, volumes, mounts)
        label = drive["drive"] or ""
        head = {
            "name": root.name,
            "private": root.local_only or root.is_intake,
            "drive": "" if settings_file.unsafe(label) else label,
            "drive_kind": drive["kind"],
            "drive_seen": _date(drive["seen"]),
            "checked": _date(root.last_reconciled_at),
        }
        written_head = False
        after = uuid.UUID(int=0)
        while True:
            rows = (
                await db.execute(
                    select(
                        Asset.id,
                        Asset.full_path,
                        Asset.filename,
                        Asset.size_bytes,
                        Asset.sha256,
                        Asset.file_modified_at,
                        Asset.status,
                        Asset.missing_since,
                        Asset.last_seen_at,
                        Asset.private_found,
                    )
                    .where(*in_root, Asset.id > after)
                    .order_by(Asset.id)
                    .limit(BATCH)
                )
            ).all()
            if not rows:
                break
            after = rows[-1].id
            judged = await asyncio.to_thread(
                _judge, rows, root, privacy, private_folders, private_files, unsafe_name, left
            )
            lines: list[bytes] = []
            for line in judged:
                if not written_head:
                    head_line = _line({"folder": head})
                    lines.append(head_line)
                    out.size += len(head_line)
                    written_head = True
                if not out.fits(line):
                    left["over_limit"] += 1
                    continue
                lines.append(line)
                out.entries += 1
                out.size += len(line)
            await out.write(lines)


async def search(db: AsyncSession, words: str) -> dict[str, Any]:
    """This computer's records whose name holds the words, with where each was last seen."""
    like = words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = (
        await db.execute(
            select(Asset, WatchedRoot)
            .join(WatchedRoot, WatchedRoot.id == Asset.root_id)
            .where(Asset.filename.ilike(f"%{like}%"), Asset.status.not_in(_NOT_IN_A_MAP))
            .order_by(Asset.filename, Asset.full_path)
            .limit(SEARCH_LIMIT + 1)
        )
    ).all()
    volumes, mounts = await _drives(db)
    roots = list((await db.scalars(select(WatchedRoot))).all())
    privacy = await _privacy(db, roots)
    imported = (
        await db.execute(
            select(FileMapEntry, FileMap)
            .join(FileMap, FileMap.id == FileMapEntry.map_id)
            .where(FileMapEntry.name.ilike(f"%{like}%"))
            .order_by(FileMapEntry.name, FileMapEntry.path)
            .limit(SEARCH_LIMIT + 1)
        )
    ).all()
    hits = []
    for asset, root in rows[:SEARCH_LIMIT]:
        drive = _drive(root, volumes, mounts)
        inside = _inside(asset.full_path, root.root_path)
        hits.append(
            {
                "pc": None,
                "as_of": None,
                "name": asset.filename,
                "folder": root.name,
                "inside": inside or asset.filename,
                "size_bytes": asset.size_bytes,
                "drive": drive["drive"],
                "drive_connected": drive["connected"],
                "drive_seen_at": drive["seen"],
                "seen_at": asset.last_seen_at,
                "missing_since": asset.missing_since
                if asset.status == AssetStatus.MISSING
                else None,
                "private": bool(privacy.holders(root, asset.full_path))
                or privacy.by_content(asset, inside),
            }
        )
    # An imported drive's state is as old as its map: whether it is connected is not known.
    hits += [
        {
            "pc": kept.pc,
            "as_of": kept.written_at,
            "name": entry.name,
            "folder": entry.folder,
            "inside": entry.path,
            "size_bytes": entry.size_bytes,
            "drive": entry.drive or None,
            "drive_connected": None,
            "drive_seen_at": entry.drive_seen_at,
            "seen_at": entry.seen_at,
            "missing_since": entry.missing_since,
            "private": entry.private,
        }
        for entry, kept in imported[:SEARCH_LIMIT]
    ]
    return {"hits": hits, "more": max(len(rows), len(imported)) > SEARCH_LIMIT}
