"""The list of waiting moves, to be approved together. Building and reading it moves nothing.

Each line says what would happen to one file, as of now. A line with a note cannot be ticked.
Size and time are compared here; the content hash is compared when the list is answered.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import part_status
from app.db.models import (
    ActionProposal,
    Asset,
    AuditLog,
    Category,
    LinkTargetType,
    MoveSet,
    MoveSetLine,
    Project,
    ProposalActionType,
    ProposalStatus,
)
from app.db.session import AsyncSessionLocal
from app.services.approvals import (
    CHECKED_LATER,
    allowed_move_roots,
    carry_out_taken,
    is_allowed_move_folder,
    learn_from,
    release,
)
from app.services.executor import SafeExecutionError, SafeExecutor, settle_claim
from app.services.hashing import compute_sha256, openable_path
from app.services.privacy import private_targets

logger = logging.getLogger(__name__)

MAX_LINES = 500
OPEN, RUNNING, DONE, REFUSED, STOPPED = "OPEN", "RUNNING", "DONE", "REFUSED", "STOPPED"
UNDOING, UNDONE = "UNDOING", "UNDONE"
# What became of a ticked line.
MOVED, CHANGED, FAILED = "MOVED", "CHANGED", "FAILED"
NOT_STARTED, UNCHECKED = "NOT_STARTED", "UNCHECKED"
LEFT = "LEFT"  # an undo could not put this file back; its other result is UNDONE

OUT_OF_DATE = "This list is out of date. Load it again."
BUSY = "Other moves are still running. Wait for them to finish."
NOT_TICKABLE = "A ticked line is not in this list, or cannot be ticked."
WAITING_AGAIN = "Lines not moved are waiting again."
NOTHING_TO_UNDO = "There is nothing in this list to undo."
CUT_UNDO = "The app closed before this file was put back."

# The lists whose moves this process is running now. A list left RUNNING that is not here was cut.
_running: set[uuid.UUID] = set()


class SetRefused(Exception):
    """The answer was not taken; nothing changed."""


# Why a line cannot be ticked.
FILE_MISSING = "FILE_MISSING"
FILE_CHANGED = "FILE_CHANGED"
NOT_ALLOWED = "DESTINATION_NOT_ALLOWED"
ALREADY_THERE = "ALREADY_THERE"
EXISTS = "DESTINATION_EXISTS"
SAME_DESTINATION = "SAME_DESTINATION"
NOT_READABLE = "FILE_NOT_READABLE"
TARGET_GONE = "TARGET_GONE"
# Found only when a list is answered.
ALREADY_ANSWERED, PROPOSAL_CHANGED = "ALREADY_ANSWERED", "PROPOSAL_CHANGED"
TARGET_CHANGED = "TARGET_CHANGED"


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
    allowed = await allowed_move_roots(db, paused_too=True)
    listed = [(row.id, row.payload, row.full_path) for row in rows]
    names = await target_names(db, [payload for _, payload, _ in listed])
    lines = await asyncio.to_thread(_lines, listed, allowed, names)

    private = await private_targets(db)
    for line in lines:
        line.target_private = line.target_id in private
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
    """The list as it stands. Reading it changes nothing."""
    return await db.get(MoveSet, set_id, populate_existing=True)


async def latest_move_set(db: AsyncSession) -> MoveSet | None:
    """The newest list that moved, or may move, anything: for a screen that was reloaded."""
    return await db.scalar(
        select(MoveSet)
        .where(MoveSet.status.not_in((OPEN, REFUSED)))
        .order_by(MoveSet.created_at.desc())
        .limit(1)
    )


async def _move_entries(db: AsyncSession, set_id: uuid.UUID) -> list[AuditLog]:
    """The moves this list made, the last first."""
    found = await db.scalars(
        select(AuditLog)
        .where(AuditLog.action_type == "MOVE", AuditLog.details["move_set"].astext == str(set_id))
        .order_by(AuditLog.created_at.desc())
    )
    return list(found.all())


def _to_undo(lines: list[MoveSetLine]) -> list[MoveSetLine]:
    return [line for line in lines if line.result == MOVED and line.undo_result != UNDONE]


def _finish_undo(move_set: MoveSet) -> None:
    back = sum(line.undo_result == UNDONE for line in move_set.lines)
    left = sum(line.undo_result == LEFT for line in move_set.lines)
    move_set.status = UNDONE
    move_set.detail = f"{back} file(s) went back."
    if left:
        move_set.detail += f" {left} could not be put back; each says why."


async def _outcome(db: AsyncSession, set_id: uuid.UUID, proposal_id: uuid.UUID) -> str:
    """What became of a line's move, from its proposal and the audit entry."""
    proposal = await db.get(ActionProposal, proposal_id, populate_existing=True)
    status = proposal.status if proposal else None
    if status == ProposalStatus.APPROVED:
        return UNCHECKED  # its file cannot be looked at yet
    if status in (ProposalStatus.PROPOSED, ProposalStatus.EXPIRED):
        return NOT_STARTED
    if status != ProposalStatus.EXECUTED:
        return FAILED
    moved_here = await db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.proposal_id == proposal_id,
            AuditLog.action_type == "MOVE",
            AuditLog.details["move_set"].astext == str(set_id),
        )
        .limit(1)
    )
    return MOVED if moved_here else NOT_STARTED  # approved on its own since


async def close_cut_sets(db: AsyncSession, only: uuid.UUID | None = None) -> None:
    """Close lists whose moves were cut off, and look again at lines not checked yet.

    For the start, after the audit entries are settled and while no list runs. `only` is for
    the one list this process just stopped running on an error.
    """
    unchecked = select(MoveSetLine.set_id).where(
        MoveSetLine.ticked, MoveSetLine.result == UNCHECKED
    )
    cut = MoveSet.status.in_((RUNNING, UNDOING))
    which = MoveSet.id == only if only else or_(cut, MoveSet.id.in_(unchecked))
    for move_set in (await db.scalars(select(MoveSet).where(which))).all():
        # While RUNNING every ticked line without a result was cut off.
        open_results = (None, UNCHECKED) if move_set.status == RUNNING else (UNCHECKED,)
        for line in [x for x in move_set.lines if x.ticked and x.result in open_results]:
            await settle_claim(db, line.proposal_id)  # asks again if nothing moved
            line.result = await _outcome(db, move_set.id, line.proposal_id)
            line.detail = None
        if move_set.status == RUNNING:
            move_set.status = STOPPED
            move_set.detail = f"The app closed while these moves ran. {WAITING_AGAIN}"
        elif move_set.status == UNDOING:
            entries = await _move_entries(db, move_set.id)
            back = {e.proposal_id for e in entries if e.reverted_at}
            for line in _to_undo(move_set.lines):
                if line.undo_result is None:
                    line.undo_result = UNDONE if line.proposal_id in back else LEFT
                    line.undo_detail = None if line.proposal_id in back else CUT_UNDO
            _finish_undo(move_set)
        await db.commit()


async def take_set(
    db: AsyncSession, set_id: uuid.UUID, fingerprint: str, line_ids: list[uuid.UUID]
) -> MoveSet:
    """Take the owner's answer to a list, once. Nothing is checked or moved yet: `run_set` does.

    Raises SetRefused, and then nothing has changed.
    """
    if _running:
        raise SetRefused(BUSY)
    _running.add(set_id)  # before any await, so two answers cannot both pass
    try:
        taken = await db.execute(
            update(MoveSet)
            .where(
                MoveSet.id == set_id,
                MoveSet.status == OPEN,
                MoveSet.fingerprint == fingerprint,
            )
            .values(status=RUNNING)
        )
        move_set = await db.get(MoveSet, set_id, populate_existing=True)
        if not getattr(taken, "rowcount", 0) or move_set is None:
            raise SetRefused(OUT_OF_DATE)
        lines = {line.id: line for line in move_set.lines}
        wanted = set(line_ids)
        if not wanted or any(i not in lines or lines[i].note for i in wanted):
            raise SetRefused(NOT_TICKABLE)
        for line_id in wanted:
            lines[line_id].ticked = True
        await db.commit()
    except BaseException:
        _running.discard(set_id)
        await db.rollback()
        raise
    return move_set


def _file_note(
    line: MoveSetLine, payload: dict[str, Any], current: str, allowed: list[str]
) -> str | None:
    """One ticked file, looked at again, its content included."""
    note = _note(payload, current, allowed)
    if note:
        return note
    return None if compute_sha256(openable_path(current)) == line.file_sha256 else FILE_CHANGED


async def _check(db: AsyncSession, lines: list[MoveSetLine]) -> dict[uuid.UUID, str]:
    """Every ticked line against what was shown. Returns the ones that differ, with why."""
    allowed = await allowed_move_roots(db, paused_too=True)
    found: dict[uuid.UUID, str] = {}
    looked: list[tuple[MoveSetLine, dict[str, Any], str]] = []
    for line in lines:
        proposal = await db.get(ActionProposal, line.proposal_id, populate_existing=True)
        if proposal is None or proposal.status != ProposalStatus.PROPOSED:
            found[line.id] = ALREADY_ANSWERED
            continue
        asset = await db.get(Asset, proposal.asset_id, populate_existing=True)
        payload = proposal.payload
        target = _target(payload)
        name = (await target_names(db, [payload])).get(target) if target else None
        shown = (line.target_type, line.target_id) if line.target_type else None
        if asset is None or asset.full_path != line.source_path:
            found[line.id] = FILE_CHANGED
        elif (
            str(payload.get("destination_path") or "") != line.destination
            or payload.get("file_sha256") != line.file_sha256
        ):
            found[line.id] = PROPOSAL_CHANGED
        elif target != shown or (target and name != line.target_name):
            found[line.id] = TARGET_GONE if target and name is None else TARGET_CHANGED
        else:
            looked.append((line, dict(payload), asset.full_path))
    places: dict[uuid.UUID, tuple[Any, ...]] = {}
    for line, payload, current in looked:
        try:
            note = await asyncio.to_thread(_file_note, line, payload, current, allowed)
        except OSError:
            note = NOT_READABLE
        if note:
            found[line.id] = note
        else:
            places[line.id] = await asyncio.to_thread(place_key, Path(line.destination))
    times = Counter(places.values())
    found.update({i: SAME_DESTINATION for i, place in places.items() if times[place] > 1})
    return found


async def _take_proposals(db: AsyncSession, lines: list[MoveSetLine]) -> bool:
    """Take every ticked proposal in one statement. False if one was answered meanwhile."""
    ids = {line.proposal_id for line in lines}
    taken = await db.execute(
        update(ActionProposal)
        .where(ActionProposal.id.in_(ids), ActionProposal.status == ProposalStatus.PROPOSED)
        .values(status=ProposalStatus.APPROVED, decided_at=datetime.now(UTC))
    )
    return getattr(taken, "rowcount", 0) == len(ids)


async def _start(set_id: uuid.UUID) -> list[tuple[uuid.UUID, uuid.UUID]] | None:
    """Check every ticked line and take its proposal. (line, proposal) to move, or None: nothing
    may move, and the list says which lines differ."""
    async with AsyncSessionLocal() as db:
        move_set = await db.get(MoveSet, set_id)
        if move_set is None or move_set.status != RUNNING:
            return None
        ticked = [line for line in move_set.lines if line.ticked]
        differs = await _check(db, ticked)
        if not differs:
            if await _take_proposals(db, ticked):
                await db.commit()
                return [(line.id, line.proposal_id) for line in ticked]
            await db.rollback()  # one was answered during the check: none is taken
            move_set = await db.get(MoveSet, set_id, populate_existing=True)
            assert move_set is not None  # it was there a moment ago
            ticked = [line for line in move_set.lines if line.ticked]
            differs = await _check(db, ticked)
        for line in ticked:
            if line.id in differs:
                line.result, line.detail = CHANGED, differs[line.id]
        move_set.status = REFUSED
        move_set.detail = (
            f"Nothing was moved: {len(differs)} ticked line(s) changed since the list was shown."
        )
        await db.commit()
        return None


async def _record(line_id: uuid.UUID, result: str, detail: str | None) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(MoveSetLine)
            .where(MoveSetLine.id == line_id)
            .values(result=result, detail=detail)
        )
        await db.commit()


async def _close(set_id: uuid.UUID, status: str, detail: str | None = None) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(MoveSet).where(MoveSet.id == set_id).values(status=status, detail=detail)
        )
        await db.commit()


async def _move_line(set_id: uuid.UUID, proposal_id: uuid.UUID) -> tuple[str, str | None]:
    """One taken line, through the same path as a single approval."""
    async with AsyncSessionLocal() as db:
        try:
            proposal = await db.get(ActionProposal, proposal_id)
            if proposal is None:
                return FAILED, "The proposal is gone."
            done = await carry_out_taken(db, proposal, move_set=set_id)
        except Exception:
            logger.warning("A move in list %s failed", set_id, exc_info=True)
            await release(db, proposal_id)
            result = await _outcome(db, set_id, proposal_id)  # it may have moved before that
            if result == UNCHECKED:
                return UNCHECKED, CHECKED_LATER
            if result != MOVED:
                return FAILED, "Something went wrong with this move."
            done = {"final_status": "EXECUTED"}
    status = done["final_status"]
    if status == "EXECUTED":
        await learn_from(proposal_id)
        return MOVED, None
    if status == "MOVE_UNCHECKED":
        return UNCHECKED, done.get("move_error")
    return FAILED, done.get("move_error") or "The file changed, so it was not moved."


async def _give_back(lines: list[tuple[uuid.UUID, uuid.UUID]]) -> None:
    """Lines never started: their proposals wait for an answer again."""
    for line_id, proposal_id in lines:
        async with AsyncSessionLocal() as db:
            await settle_claim(db, proposal_id)
        await _record(line_id, NOT_STARTED, None)


async def _run(set_id: uuid.UUID) -> None:
    lines = await _start(set_id)
    if lines is None:
        return
    for number, (line_id, proposal_id) in enumerate(lines):
        if part_status.stop_asked():
            await _give_back(lines[number:])
            await _close(set_id, STOPPED, f"The app was closing. {WAITING_AGAIN}")
            return
        result, detail = await _move_line(set_id, proposal_id)
        await _record(line_id, result, detail)
        if result != MOVED:
            await _give_back(lines[number + 1 :])
            why = f"One move failed, so the rest was not started. {WAITING_AGAIN}"
            await _close(set_id, STOPPED, why)
            return
    await _close(set_id, DONE)


async def take_undo(db: AsyncSession, set_id: uuid.UUID) -> MoveSet:
    """Take the owner's request to undo a list. Nothing moves yet: `run_undo` does.

    Raises SetRefused, and then nothing has changed.
    """
    if _running:
        raise SetRefused(BUSY)
    _running.add(set_id)  # before any await, so two requests cannot both pass
    try:
        taken = await db.execute(
            update(MoveSet)
            .where(MoveSet.id == set_id, MoveSet.status.in_((DONE, STOPPED, UNDONE)))
            .values(status=UNDOING, detail=None)
        )
        move_set = await db.get(MoveSet, set_id, populate_existing=True)
        if not getattr(taken, "rowcount", 0) or move_set is None or not _to_undo(move_set.lines):
            raise SetRefused(NOTHING_TO_UNDO)
        for line in _to_undo(move_set.lines):
            line.undo_result = line.undo_detail = None
        await db.commit()
    except BaseException:
        _running.discard(set_id)
        await db.rollback()
        raise
    return move_set


async def _undo_line(entry_id: uuid.UUID) -> tuple[str, str | None]:
    """One move put back, through the same path as a single undo."""
    async with AsyncSessionLocal() as db:
        try:
            await SafeExecutor.rollback_audit_log(db, entry_id)
        except SafeExecutionError as exc:  # changed since, in use, the old name is taken
            await db.rollback()
            return LEFT, str(exc)
        except Exception:
            logger.warning("Could not undo entry %s", entry_id, exc_info=True)
            await db.rollback()
            entry = await db.get(AuditLog, entry_id, populate_existing=True)
            if entry is None or entry.reverted_at is None:
                return LEFT, "Something went wrong with this file."
    return UNDONE, None


async def _record_undo(line_id: uuid.UUID, result: str, detail: str | None) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(MoveSetLine)
            .where(MoveSetLine.id == line_id)
            .values(undo_result=result, undo_detail=detail)
        )
        await db.commit()


async def _undo(set_id: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        move_set = await db.get(MoveSet, set_id)
        if move_set is None or move_set.status != UNDOING:
            return
        lines = {line.proposal_id: line.id for line in _to_undo(move_set.lines)}
        moves = [
            (lines[e.proposal_id], e.id, e.reverted_at is not None)
            for e in await _move_entries(db, set_id)
            if e.proposal_id in lines
        ]
    for line_id in set(lines.values()) - {line_id for line_id, _, _ in moves}:
        await _record_undo(line_id, LEFT, "There is no record of this move.")
    # The last move first. A file that cannot go back stays, and the others still go.
    for line_id, entry_id, back in moves:
        if part_status.stop_asked():
            result, detail = LEFT, "The app was closing."
        elif back:
            result, detail = UNDONE, None  # undone on its own since
        else:
            result, detail = await _undo_line(entry_id)
        await _record_undo(line_id, result, detail)
    async with AsyncSessionLocal() as db:
        move_set = await db.get(MoveSet, set_id)
        if move_set is not None:
            _finish_undo(move_set)
            await db.commit()


async def _behind_the_request(set_id: uuid.UUID, job: Callable[..., Awaitable[None]]) -> None:
    try:
        await job(set_id)
    except Exception:
        logger.exception("The list %s stopped on an error", set_id)
        try:
            async with AsyncSessionLocal() as db:
                await close_cut_sets(db, only=set_id)
        except Exception:
            logger.warning("Could not close list %s", set_id, exc_info=True)
    finally:
        _running.discard(set_id)


async def run_set(set_id: uuid.UUID) -> None:
    """Check a taken list and move its ticked files. Runs after the answer has been sent."""
    await _behind_the_request(set_id, _run)


async def run_undo(set_id: uuid.UUID) -> None:
    """Put a taken list's files back. Runs after the answer has been sent."""
    await _behind_the_request(set_id, _undo)
