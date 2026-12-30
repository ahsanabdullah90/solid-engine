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
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    Category,
    LinkTargetType,
    WatchedRoot,
    utcnow,
)
from app.db.models_system import StorageVolume
from app.services import settings_file
from app.services.privacy import detect_sensitivity
from app.services.storage_volumes import volume_for_path

FORMAT = 1
MAX_ENTRIES = 500_000
MAX_UNPACKED = 300_000_000  # bytes
BATCH = 2000
SUFFIX = ".jsonl.gz"
# Set aside and archived records are not files that live somewhere.
_NOT_IN_A_MAP = (AssetStatus.ARCHIVED, AssetStatus.QUARANTINED)
SEARCH_LIMIT = 100


def _date(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def _inside(path: str, root: str) -> str | None:
    file, base = Path(path), Path(root)
    return file.relative_to(base).as_posix() if file.is_relative_to(base) else None


async def _drives(db: AsyncSession) -> tuple[dict[str, StorageVolume], list[str]]:
    """The last stored state of each drive; nothing is asked of a drive here."""
    volumes = {v.mount_point: v for v in (await db.scalars(select(StorageVolume))).all()}
    return volumes, list(volumes)


async def _in_private_categories(db: AsyncSession) -> set[uuid.UUID]:
    parent = aliased(Category)
    return set(
        await db.scalars(
            select(AssetLink.asset_id)
            .join(Category, Category.id == AssetLink.target_id)
            .outerjoin(parent, parent.id == Category.parent_id)
            .where(
                AssetLink.target_type == LinkTargetType.CATEGORY,
                or_(Category.is_sensitive.is_(True), parent.is_sensitive.is_(True)),
            )
        )
    )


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


async def _write(
    db: AsyncSession,
    out: _Out,
    roots: list[WatchedRoot],
    private_folders: set[uuid.UUID],
    private_files: bool,
    left: Counter[str],
) -> None:
    volumes, mounts = await _drives(db)
    by_category = await _in_private_categories(db)
    private_places = [Path(r.root_path) for r in roots if r.local_only or r.is_intake]
    pc = settings_file.pc_name()
    await out.write([_line({"solid_engine_map": FORMAT, "pc": pc, "written": _date(utcnow())})])

    for root in roots:
        folder_private = root.local_only or root.is_intake
        in_root = Asset.root_id == root.id, Asset.status.not_in(_NOT_IN_A_MAP)
        unsafe_name = settings_file.unsafe(root.name)
        mount = volume_for_path(root.root_path, mounts)
        volume = volumes.get(mount) if mount else None
        label = volume.label if volume else ""
        head = {
            "name": root.name,
            "private": folder_private,
            "drive": "" if settings_file.unsafe(label) else label,
            "drive_kind": volume.kind.value if volume else None,
            "drive_seen": _date(volume.last_seen_at) if volume else None,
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
            lines: list[bytes] = []
            for row in rows:
                inside = _inside(row.full_path, root.root_path)
                file = Path(row.full_path)
                # A file of an open folder that lies inside a private one is private too.
                in_private = folder_private or any(file.is_relative_to(p) for p in private_places)
                if in_private and root.id not in private_folders:
                    left["private_folder"] += 1
                    continue
                by_content = bool(row.private_found) or row.id in by_category
                if not by_content and inside is not None:
                    by_content = detect_sensitivity(inside, row.filename, "", False)
                if by_content and not private_files:
                    left["private_file"] += 1
                    continue
                if unsafe_name or inside is None or settings_file.unsafe(inside):
                    left["unsafe_name"] += 1
                    continue
                line = _line(
                    {
                        "f": inside,
                        "size": row.size_bytes,
                        "sha256": row.sha256,
                        "modified": _date(row.file_modified_at),
                        "missing_since": _date(row.missing_since)
                        if row.status == AssetStatus.MISSING
                        else None,
                        "seen": _date(row.last_seen_at),
                        "private": in_private or by_content,
                    }
                )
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
    hits = []
    for asset, root in rows[:SEARCH_LIMIT]:
        mount = volume_for_path(asset.full_path, mounts)
        volume = volumes.get(mount) if mount else None
        hits.append(
            {
                "name": asset.filename,
                "folder": root.name,
                "inside": _inside(asset.full_path, root.root_path) or asset.filename,
                "size_bytes": asset.size_bytes,
                "drive": (volume.label or volume.mount_point) if volume else None,
                "drive_connected": volume.is_online if volume else None,
                "drive_seen_at": volume.last_seen_at if volume else None,
                "seen_at": asset.last_seen_at,
                "missing_since": asset.missing_since
                if asset.status == AssetStatus.MISSING
                else None,
                "private": root.local_only or root.is_intake or bool(asset.private_found),
            }
        )
    return {"hits": hits, "more": len(rows) > SEARCH_LIMIT}
