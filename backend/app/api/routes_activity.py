"""The activity log and the record of what left this PC, as pages and as CSV files."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import ConfigDict
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import ActivityEvent, Asset, Project, SentRecord, WatchedRoot
from app.db.models_vault import VaultItem, VaultItemStatus
from app.db.session import get_db

router = APIRouter(prefix="/api", tags=["activity"])

EXPORT_LIMIT = 50_000


class SentRecordRead(Answer):
    """One thing that left this PC. "started" means the app stopped during the send."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    finished_at: datetime | None
    service: str
    purpose: str
    file_names: list[str]
    size_bytes: int | None
    cost_usd: float | None  # an estimate when the send failed
    outcome: str


class SentRecordPage(Answer):
    total: int
    items: list[SentRecordRead]


class ActivityEntry(Answer):
    id: str
    at: datetime
    actor: str
    action: str
    words: str
    target_kind: str | None
    target_name: str | None
    result: str
    duration_ms: int
    error: str | None
    count: int


class ActivityPage(Answer):
    total: int
    entries: list[ActivityEntry]


# Where the name of a target is looked up, when the page is shown.
_NAMED = {
    "root": (WatchedRoot.id, WatchedRoot.name),
    "asset": (Asset.id, Asset.filename),
    "project": (Project.id, Project.name),
}


def _filtered(
    query: Select,
    since: datetime | None,
    until: datetime | None,
    action: str | None,
    result: str | None,
    actor: str | None,
) -> Select:
    if since:
        query = query.where(ActivityEvent.at >= since)
    if until:
        query = query.where(ActivityEvent.at < until)
    if action:  # by its address, or by the words shown, which come from the function's name
        query = query.where(
            or_(
                ActivityEvent.action.icontains(action, autoescape=True),
                ActivityEvent.name.icontains(action.replace(" ", "_"), autoescape=True),
            )
        )
    if actor:
        query = query.where(ActivityEvent.actor == actor)
    if result:
        query = query.where(ActivityEvent.result == result)
    return query


def _words(row: ActivityEvent) -> str:
    """ "create_watched_root" reads "Create watched root"; no list to keep up."""
    text = row.name.removesuffix("_job").replace("_", " ") if row.name else row.action
    return text[:1].upper() + text[1:]


async def _entries(db: AsyncSession, rows: Iterable[ActivityEvent]) -> list[ActivityEntry]:
    rows = list(rows)
    names: dict[tuple[str, str], str] = {}
    for kind, (id_column, name_column) in _NAMED.items():
        ids = set()
        for row in rows:
            if row.target_kind == kind and row.target_id:
                try:
                    ids.add(uuid.UUID(row.target_id))
                except ValueError:
                    continue
        # In batches: one query takes at most 32,767 values, and an export can name more.
        ordered = list(ids)
        for start in range(0, len(ordered), 10_000):
            batch = ordered[start : start + 10_000]
            found = await db.execute(select(id_column, name_column).where(id_column.in_(batch)))
            names.update({(kind, str(key)): name for key, name in found.all()})
            if kind != "asset":
                continue
            # The vault names its files only while unlocked, so this page never does.
            sealed = await db.scalars(
                select(VaultItem.asset_id).where(
                    VaultItem.asset_id.in_(batch), VaultItem.status == VaultItemStatus.SEALED
                )
            )
            names.update({(kind, str(key)): "a sealed file" for key in sealed.all()})
    return [
        ActivityEntry(
            id=str(row.id),
            at=row.at,
            actor=row.actor,
            action=row.action,
            words=_words(row),
            target_kind=row.target_kind,
            target_name=names.get((row.target_kind or "", row.target_id or "")),
            result=row.result,
            duration_ms=row.duration_ms,
            error=row.error,
            count=row.count,
        )
        for row in rows
    ]


ResultFilter = Literal["done", "refused", "failed"] | None
ActorFilter = Literal["you", "app", "rule"] | None


@router.get("/activity", response_model=ActivityPage)
async def list_activity(
    since: datetime | None = None,
    until: datetime | None = None,
    action: str | None = Query(None, max_length=128),
    result: ResultFilter = None,
    actor: ActorFilter = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> ActivityPage:
    filters = (since, until, action, result, actor)
    total = await db.scalar(_filtered(select(func.count(ActivityEvent.id)), *filters))
    rows = await db.scalars(
        _filtered(select(ActivityEvent), *filters)
        .order_by(ActivityEvent.at.desc(), ActivityEvent.id)
        .limit(limit)
        .offset(offset)
    )
    return ActivityPage(total=total or 0, entries=await _entries(db, rows.all()))


def _cell(value: object) -> str:
    """A spreadsheet runs a cell that starts like a formula; a file's name may do that."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _csv(name: str, header: list[str], rows: Iterable[list[object]]) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([_cell(value) for value in row] for row in rows)
    return Response(
        "\ufeff" + out.getvalue(),  # so Excel reads names in any script
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/activity/export", response_class=Response)
async def export_activity(
    since: datetime | None = None,
    until: datetime | None = None,
    action: str | None = Query(None, max_length=128),
    result: ResultFilter = None,
    actor: ActorFilter = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    rows = await db.scalars(
        _filtered(select(ActivityEvent), since, until, action, result, actor)
        .order_by(ActivityEvent.at.desc())
        .limit(EXPORT_LIMIT)
    )
    return _csv(
        "activity.csv",
        [
            "time (UTC)",
            "who",
            "action",
            "address",
            "target",
            "result",
            "milliseconds",
            "error",
            "times",
        ],
        (
            [
                e.at.isoformat(),
                e.actor,
                e.words,
                e.action,
                e.target_name or e.target_kind,
                e.result,
                e.duration_ms,
                e.error,
                e.count,
            ]
            for e in await _entries(db, rows.all())
        ),
    )


Outcome = Literal["started", "sent", "failed", "not_sent"] | None
OUTCOME_WORDS = {
    "started": "Not known: the app stopped during this send",
    "sent": "Sent",
    "failed": "Failed",
    "not_sent": "Not sent",
}


def _sent_filtered(
    query: Select, since: datetime | None, until: datetime | None, outcome: str | None
) -> Select:
    if since:
        query = query.where(SentRecord.created_at >= since)
    if until:
        query = query.where(SentRecord.created_at < until)
    if outcome:
        query = query.where(SentRecord.outcome == outcome)
    return query


@router.get("/sent", response_model=SentRecordPage)
async def list_sent_records(
    since: datetime | None = None,
    until: datetime | None = None,
    outcome: Outcome = None,
    limit: int = Query(default=100, ge=1, le=100_000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """What left this PC, newest first (`services/sent_log.py`)."""
    filters = (since, until, outcome)
    total = await db.scalar(_sent_filtered(select(func.count(SentRecord.id)), *filters))
    rows = await db.scalars(
        _sent_filtered(select(SentRecord), *filters)
        .order_by(SentRecord.created_at.desc(), SentRecord.id)
        .limit(limit)
        .offset(offset)
    )
    return {"total": total or 0, "items": list(rows.all())}


@router.get("/sent/export", response_class=Response)
async def export_sent(
    since: datetime | None = None,
    until: datetime | None = None,
    outcome: Outcome = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    rows = await db.scalars(
        _sent_filtered(select(SentRecord), since, until, outcome)
        .order_by(SentRecord.created_at.desc())
        .limit(EXPORT_LIMIT)
    )
    return _csv(
        "what-left-this-pc.csv",
        ["time (UTC)", "service", "purpose", "files", "bytes", "cost (USD)", "outcome"],
        (
            [
                r.created_at.isoformat(),
                r.service,
                r.purpose,
                "; ".join(r.file_names),
                r.size_bytes,
                f"{r.cost_usd} (estimate)"
                if r.outcome == "failed" and r.cost_usd is not None
                else r.cost_usd,
                OUTCOME_WORDS.get(r.outcome, r.outcome),
            ]
            for r in rows.all()
        ),
    )
