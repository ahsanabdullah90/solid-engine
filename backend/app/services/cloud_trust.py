"""Which copies in the cloud this computer may rely on. Core.

A database loaded from another computer names the same folders, so the same cloud paths, and
that computer can still be uploading there. What it uploaded is history here, and no file is
moved aside or purged on the strength of a copy it can still replace.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, WatchedRoot

UPLOADED = "CLOUD_UPLOAD_VERIFIED"
LOADED = "LOADED_ON_NEW_COMPUTER"
NOT_RELIED_ON = (
    "The copy in the cloud may belong to another computer, which could replace it, "
    "so it is not relied on."
)
# A watched folder's own place in the cloud (cloud_reconciliation.own_place).
_PLACE = re.compile(r"(?<![^/])solid engine/([0-9a-f]{8})(?=/)")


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
        if details and details.get("remote_name") == remote_name and details.get("remote_path")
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
