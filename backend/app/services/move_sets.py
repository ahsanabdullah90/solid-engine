"""The list of waiting moves, to be approved together. Building and reading it moves nothing.

Each line says what would happen to one file, as of now. A line with a note cannot be ticked.
Size and time are compared here; the content hash is compared when the list is answered.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ActionProposal,
    Asset,
    Category,
    LinkTargetType,
    MoveSet,
    MoveSetLine,
    Project,
    ProposalActionType,
    ProposalStatus,
)
from app.services.approvals import allowed_move_roots, is_allowed_move_folder
from app.services.hashing import openable_path

MAX_LINES = 500
OPEN = "OPEN"

# Why a line cannot be ticked.
FILE_MISSING = "FILE_MISSING"
FILE_CHANGED = "FILE_CHANGED"
NOT_ALLOWED = "DESTINATION_NOT_ALLOWED"
ALREADY_THERE = "ALREADY_THERE"
EXISTS = "DESTINATION_EXISTS"
SAME_DESTINATION = "SAME_DESTINATION"
NOT_READABLE = "FILE_NOT_READABLE"
TARGET_GONE = "TARGET_GONE"


def _name_key(name: str) -> str:
    """A name as Windows sees it: case does not count, nor dots and spaces at the end."""
    return name.rstrip(" .").casefold()


def place_key(path: Path) -> tuple[Any, ...]:
    """Equal for two paths that are the same place, also through a link or a second name of a
    folder. The nearest folder that exists is known by what it is, not by how it is written."""
    below = [_name_key(path.name)]
    folder = path.parent
    while True:
        try:
            found = openable_path(folder).stat()
        except OSError:
            found = None
        if found is not None and found.st_ino:
            return (found.st_dev, found.st_ino, *reversed(below))
        if folder.parent == folder:  # no folder on the way can be asked
            return (os.path.normcase(str(folder)), *reversed(below))
        below.append(_name_key(folder.name))
        folder = folder.parent


def _note(payload: dict[str, Any], current: str | None, allowed: list[str]) -> str | None:
    """What is wrong with one move on its own, if anything."""
    if current is None:
        return FILE_MISSING
    source = openable_path(current)
    if not source.is_file():
        return FILE_MISSING
    stat = source.stat()
    if (
        not payload.get("file_sha256")
        or payload.get("source_path", current) != current
        or payload.get("file_size") != stat.st_size
        or payload.get("file_modified") != datetime.fromtimestamp(stat.st_mtime, UTC).isoformat()
    ):
        return FILE_CHANGED
    destination = payload.get("destination_path")
    if not destination or is_allowed_move_folder(str(Path(destination).parent), allowed) is None:
        return NOT_ALLOWED
    if place_key(Path(destination)) == place_key(Path(current)):
        return ALREADY_THERE
    # Also covers a name where another line's file still lies.
    if openable_path(destination).exists():
        return EXISTS
    return None


def _target(payload: dict[str, Any]) -> tuple[str, uuid.UUID] | None:
    try:
        return LinkTargetType(payload["target_type"]).value, uuid.UUID(payload["target_id"])
    except (KeyError, ValueError, TypeError):
        return None


async def target_names(
    db: AsyncSession, payloads: list[dict[str, Any]]
) -> dict[tuple[str, uuid.UUID], str]:
    """The present name of every project or category these moves would file under."""
    wanted = {found for payload in payloads if (found := _target(payload))}
    names: dict[tuple[str, uuid.UUID], str] = {}
    for kind, model in ((LinkTargetType.PROJECT, Project), (LinkTargetType.CATEGORY, Category)):
        ids = [target for of, target in wanted if of == kind.value]
        if ids:
            rows = await db.execute(select(model.id, model.name).where(model.id.in_(ids)))
            names.update({(kind.value, row.id): row.name for row in rows})
    return names


def _note_or_unreadable(
    payload: dict[str, Any], current: str | None, allowed: list[str]
) -> str | None:
    """One file that cannot be looked at must not take the whole list away."""
    try:
        return _note(payload, current, allowed)
    except OSError:
        return NOT_READABLE


def _lines(
    waiting: list[tuple[uuid.UUID, dict[str, Any], str | None]],
    allowed: list[str],
    names: dict[tuple[str, uuid.UUID], str],
) -> list[MoveSetLine]:
    lines = []
    for position, (proposal_id, payload, current) in enumerate(waiting):
        target = _target(payload)
        name = names.get(target) if target else None
        note = _note_or_unreadable(payload, current, allowed)
        if target and name is None:
            note = note or TARGET_GONE
        lines.append(
            MoveSetLine(
                id=uuid.uuid4(),
                proposal_id=proposal_id,
                position=position,
                source_path=current or str(payload.get("source_path") or ""),
                destination=str(payload.get("destination_path") or ""),
                file_sha256=payload.get("file_sha256"),
                size_bytes=payload.get("file_size"),
                target_type=target[0] if target else None,
                target_id=target[1] if target else None,
                target_name=name,
                note=note,
            )
        )
    wanted = {line.id: place_key(Path(line.destination)) for line in lines if not line.note}
    times = Counter(wanted.values())
    for line in lines:
        if line.id in wanted and times[wanted[line.id]] > 1:
            line.note = SAME_DESTINATION
    return lines


def _fingerprint(lines: list[MoveSetLine]) -> str:
    """Of everything shown, so an answer can name the list it was about."""
    shown = [
        [
            str(x.id),
            x.source_path,
            x.destination,
            x.file_sha256,
            x.size_bytes,
            x.target_type,
            str(x.target_id),
            x.target_name,
            x.note,
        ]
        for x in lines
    ]
    return hashlib.sha256(json.dumps(shown).encode()).hexdigest()


async def build_move_set(db: AsyncSession) -> MoveSet:
    """List every waiting move, the oldest first. Older lists that were never answered are
    removed; an answered one stays, since audit entries name it."""
    # One list at a time, so two requests cannot both leave theirs open.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext("move_sets"))))
    waiting_moves = (
        ActionProposal.status == ProposalStatus.PROPOSED,
        ActionProposal.action_type == ProposalActionType.MOVE,
    )
    total = await db.scalar(select(func.count(ActionProposal.id)).where(*waiting_moves))
    rows = (
        await db.execute(
            select(ActionProposal.id, ActionProposal.payload, Asset.full_path)
            .outerjoin(Asset, Asset.id == ActionProposal.asset_id)
            .where(*waiting_moves)
            .order_by(ActionProposal.created_at, ActionProposal.id)
            .limit(MAX_LINES)
        )
    ).all()
    allowed = await allowed_move_roots(db)
    listed = [(row.id, row.payload, row.full_path) for row in rows]
    names = await target_names(db, [payload for _, payload, _ in listed])
    lines = await asyncio.to_thread(_lines, listed, allowed, names)

    await db.execute(delete(MoveSet).where(MoveSet.status == OPEN))  # its lines go with it
    move_set = MoveSet(
        id=uuid.uuid4(),
        status=OPEN,
        fingerprint=_fingerprint(lines),
        waiting=total or 0,
        lines=lines,
    )
    db.add(move_set)
    await db.commit()
    return move_set


async def read_move_set(db: AsyncSession, set_id: uuid.UUID) -> MoveSet | None:
    return await db.get(MoveSet, set_id)
