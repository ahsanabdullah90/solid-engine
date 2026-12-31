"""Which copies in the cloud this computer may rely on. Core.

A database loaded from another computer names the same folders, so the same cloud paths, and
that computer can still be uploading there. What it uploaded is history here, and no file is
moved aside or purged on the strength of a copy it can still replace.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import uuid
from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.db.models import AuditLog, WatchedRoot
from app.services import rclone

UPLOADED = "CLOUD_UPLOAD_VERIFIED"
LOADED = "LOADED_ON_NEW_COMPUTER"
NOT_RELIED_ON = (
    "The copy in the cloud may belong to another computer, which could replace it, "
    "so it is not relied on."
)
# A watched folder's own place in the cloud (cloud_reconciliation.own_place).
_PLACE = re.compile(r"(?<![^/])solid engine/([0-9a-f]{8})(?=/)")


# rclone kinds that only point at a folder, which may be on this computer.
_FOLDER_KINDS = frozenset({"local", "alias"})
NO_KINDS = (
    "rclone could not say what this cloud is (is it installed?), so nothing was done with it."
)
POINTS_AT_A_FOLDER = (
    "This rclone name points at a folder, which may be on this computer, "
    "so no file is sent there or freed on the strength of a copy in it."
)


def clean_remote(name: str) -> str:
    """One name for one cloud: "gdrive", "gdrive:" and " gdrive " are the same."""
    return name.lstrip().rstrip(": \t")


def same_cloud(
    column: ColumnElement[str] | InstrumentedAttribute[str], name: str
) -> ColumnElement[bool]:
    """Rows written before names were cleaned count too."""
    return cleaned(column) == clean_remote(name)


def cleaned(column: ColumnElement[str] | InstrumentedAttribute[str]) -> ColumnElement[str]:
    return func.ltrim(func.rtrim(column, ": \t"))


def remote_kinds() -> dict[str, str] | None:
    """The kind of each cloud set up in rclone, or None when rclone cannot say."""
    if not rclone.available():
        return None
    try:
        proc = rclone.list_remote_kinds()
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    kinds: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        name, colon, rest = line.partition(":")
        if colon and rest.split():
            kinds[clean_remote(name)] = rest.split()[0].lower()
    return kinds


async def why_not_a_cloud(name: str, *, holds_a_copy: bool) -> str | None:
    """None when `name` is a cloud set up in rclone; otherwise why it is not used.

    With `holds_a_copy`, a file is sent there or relied on there, so a name that only points
    at a folder is refused too.
    """
    name = clean_remote(name)
    if re.fullmatch(r"[A-Za-z]", name):  # Windows reads "D:" as the drive
        return f'"{name}" is a drive letter, not a cloud.'
    kinds = await asyncio.to_thread(remote_kinds)
    if kinds is None:
        return NO_KINDS
    kind = kinds.get(name)
    if kind is None:
        return f'rclone has no cloud set up under the name "{name}".'
    if holds_a_copy and kind in _FOLDER_KINDS:
        return POINTS_AT_A_FOLDER
    return None


def normal(path: str) -> str:
    return path.replace("\\", "/").lstrip("/").lower()


async def uploaded_from_here(db: AsyncSession, remote_name: str) -> frozenset[tuple[str, str, str]]:
    """(file id, cloud path, checksum) of every checked upload from this computer to the remote."""
    logs = await db.execute(
        select(AuditLog.details, AuditLog.sha256_after).where(AuditLog.action_type == UPLOADED)
    )
    return frozenset(
        (str(details.get("asset_id")), normal(details["remote_path"]), checksum.lower())
        for details, sha256 in logs
        if details
        and clean_remote(details.get("remote_name") or "") == clean_remote(remote_name)
        and details.get("remote_path")
        for checksum in (sha256, details.get("remote_md5"))
        if checksum
    )


class Trust(NamedTuple):
    loaded: bool  # this database came from another computer
    places: frozenset[str]  # of the folders watched here
    uploaded: frozenset[tuple[str, str, str]]

    def relies_on(
        self, asset_id: uuid.UUID | str | None, path: str, checksums: Iterable[str | None]
    ) -> bool:
        path = normal(path)
        if any(c and (str(asset_id), path, c.lower()) in self.uploaded for c in checksums):
            return True
        # After a move the folders keep their places, so only an upload from here is proof.
        return not self.loaded and all(p in self.places for p in _PLACE.findall(path))


async def trust(db: AsyncSession, remote_name: str) -> Trust:
    loaded = await db.scalar(select(AuditLog.id).where(AuditLog.action_type == LOADED).limit(1))
    roots = await db.execute(select(WatchedRoot.id, WatchedRoot.cloud_place))
    return Trust(
        loaded is not None,
        frozenset(place or root_id.hex[:8] for root_id, place in roots),
        await uploaded_from_here(db, remote_name),
    )
