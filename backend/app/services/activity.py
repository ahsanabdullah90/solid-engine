"""The activity log: what was done, by whom, how it went and how long it took.

An entry holds fixed words and ids only: never a file's content or path, a name, a search, a
question, a password or a key. Writing one never stops or undoes the action itself. The
`audit_logs` ledger that undo uses is separate and unchanged; an entry may point at a row of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
import logging
import re
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import move_state
from app.db.models import ActivityEvent, AuditLog, utcnow
from app.db.session import AsyncSessionLocal

logger = logging.getLogger("solid_engine.activity")

Actor = Literal["you", "app", "rule"]
Result = Literal["done", "refused", "failed"]

KEEP_FOR = timedelta(days=365)
DELETE_BATCH = 500
CANCELLED_WRITE_SECONDS = 5
# Changes to the app, its parts and its jobs are named in code, so they are short and fixed.
_TARGET_ID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|[a-z][a-z0-9_-]{0,31}"
)

# The number of the request or job under way. Log lines carry the same one.
request_number: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_number", default=None
)
# The ledger rows written while it was under way: (id, a rule did it).
ledger: contextvars.ContextVar[list[tuple[uuid.UUID, bool]] | None] = contextvars.ContextVar(
    "activity_ledger", default=None
)


@event.listens_for(AuditLog, "after_insert")
def _note_ledger_row(_mapper: object, _connection: object, row: AuditLog) -> None:
    seen = ledger.get()
    if seen is not None:
        details = row.details or {}
        seen.append((row.id, bool(details.get("rule_id"))))


def _writes() -> bool:
    """A copy left behind by a move, or one not yet accepted, is not written to."""
    return move_state.clone_refusal() is None and move_state.unfinished_move() is None


async def record(
    action: str,
    result: Result = "done",
    *,
    actor: Actor = "app",
    duration_ms: int = 0,
    target_kind: str | None = None,
    target_id: str | None = None,
    error: str | None = None,
    audit_log_id: uuid.UUID | None = None,
    name: str | None = None,
) -> None:
    """Add one entry, in a transaction of its own. A failure is only a warning."""
    try:
        if not _writes():
            return
        if target_id is not None and not _TARGET_ID.fullmatch(target_id):
            target_kind = target_id = None
        entry = ActivityEvent(
            actor=actor,
            action=action[:128],
            name=name[:128] if name else None,
            result=result,
            duration_ms=duration_ms,
            target_kind=target_kind,
            target_id=target_id,
            error=error[:64] if error else None,
            audit_log_id=audit_log_id,
            request_number=request_number.get(),
        )
        async with AsyncSessionLocal() as db:
            db.add(entry)
            await db.commit()
    except Exception as exc:
        logger.warning("Could not write an activity entry (%s).", type(exc).__name__)


async def record_quiet(action: str, duration_ms: int) -> None:
    """A timed job that found nothing is counted per hour, not listed each time."""
    try:
        if not _writes():
            return
        hour = utcnow().replace(minute=0, second=0, microsecond=0)
        async with AsyncSessionLocal() as db:
            entry = await db.scalar(
                select(ActivityEvent).where(
                    ActivityEvent.quiet, ActivityEvent.action == action, ActivityEvent.at == hour
                )
            )
            if entry is None:
                entry = ActivityEvent(
                    at=hour,
                    actor="app",
                    action=action,
                    name=action.removeprefix("job "),
                    result="done",
                    quiet=True,
                    count=0,
                )
                entry.duration_ms = 0
                db.add(entry)
            entry.count = (entry.count or 0) + 1
            entry.duration_ms += duration_ms
            await db.commit()
    except Exception as exc:
        logger.warning("Could not count a quiet job (%s).", type(exc).__name__)


def _elapsed(since: float) -> int:
    return int((time.monotonic() - since) * 1000)


def _target(params: dict[str, Any]) -> tuple[str | None, str | None]:
    """The first id in the address: `/api/roots/{root_id}` is the root with that id."""
    for name, value in params.items():
        if name.endswith(("_id", "_key")) or name == "key":
            return name.removesuffix("_id").removesuffix("_key"), str(value)
    return None, None


class _Watch:
    """One action from its start to its entry."""

    def __init__(self, number: str) -> None:
        self.ledger: list[tuple[uuid.UUID, bool]] = []
        self._tokens = (request_number.set(number), ledger.set(self.ledger))
        self.started = time.monotonic()

    async def write(self, action: str, result: Result, *, actor: Actor, **fields: Any) -> None:
        if any(by_rule for _, by_rule in self.ledger):
            actor = "rule"
        await record(
            action,
            result,
            actor=actor,
            duration_ms=_elapsed(self.started),
            audit_log_id=self.ledger[0][0] if self.ledger else None,
            **fields,
        )

    def close(self) -> None:
        request_number.reset(self._tokens[0])
        ledger.reset(self._tokens[1])


class ActivityLog:
    """Every request that asks for a change leaves one entry, whatever route answers it."""

    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        status = 500

        async def watched(message: dict) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        watch = _Watch(uuid.uuid4().hex)
        failure: str | None = None
        try:
            await self.app(scope, receive, watched)
        except BaseException as exc:
            failure = type(exc).__name__
            raise
        finally:
            route = getattr(scope.get("route"), "path", None)
            kind, target = _target(scope.get("path_params") or {})
            result: Result = "done" if status < 400 else "refused" if status < 500 else "failed"
            if failure:
                result = "failed"
            await watch.write(
                f"{scope['method']} {route or '(no route)'}",
                result,
                actor="you",
                name=getattr(scope.get("endpoint"), "__name__", None),
                target_kind=kind,
                target_id=target,
                error=failure or (str(status) if status >= 400 else None),
            )
            watch.close()


# Words in a job's answer that say nothing about whether it did any work.
_NOT_WORK = ("status", "reason", "model", "waiting")


def _found_nothing(outcome: object) -> bool:
    if isinstance(outcome, dict):
        return all(_found_nothing(v) for k, v in outcome.items() if k not in _NOT_WORK)
    return not outcome


def recorded(
    job: Callable, *, timed: bool = False, covered: Callable[[dict], bool] | None = None
) -> Callable:
    """A background job that leaves an entry. `timed` ones that find nothing are only counted.
    A run that `covered` answers True for is not made and leaves nothing."""
    name = getattr(job, "__name__", "unknown")
    action = f"job {name}"
    named = list(inspect.signature(job).parameters)[1:]  # without ctx

    @functools.wraps(job)  # arq knows a job by its name
    async def run(ctx: dict, *args: object, **kwargs: object) -> object:
        if covered and covered(ctx):
            return {"status": "skipped", "reason": "an_earlier_run_covered_it"}
        watch = _Watch(str(ctx.get("job_id") or uuid.uuid4().hex)[:64])
        kind, target = _target({**dict(zip(named, args, strict=False)), **kwargs})
        try:
            outcome = await job(ctx, *args, **kwargs)
        except BaseException as exc:  # a time limit or a stop cancels the job: note that too
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    watch.write(
                        action,
                        "failed",
                        actor="app",
                        name=name,
                        error=type(exc).__name__,
                        target_kind=kind,
                        target_id=target,
                    ),
                    CANCELLED_WRITE_SECONDS,
                )
            raise
        else:
            status = outcome.get("status") if isinstance(outcome, dict) else None
            failed = status in ("error", "failed")
            if timed and not failed and not watch.ledger and _found_nothing(outcome):
                await record_quiet(action, _elapsed(watch.started))
            else:
                result: Result = "failed" if failed else "done"
                await watch.write(action, result, actor="app", target_kind=kind, target_id=target)
            return outcome
        finally:
            watch.close()

    run.records_activity = True  # type: ignore[attr-defined]
    run.folds_missed_runs = covered is not None  # type: ignore[attr-defined]
    return run


async def delete_old_activity(db: AsyncSession) -> int:
    """Remove entries older than a year, a batch at a time."""
    removed = 0
    while True:
        old = (
            await db.scalars(
                select(ActivityEvent.id)
                .where(ActivityEvent.at < utcnow() - KEEP_FOR)
                .limit(DELETE_BATCH)
            )
        ).all()
        if not old:
            return removed
        await db.execute(delete(ActivityEvent).where(ActivityEvent.id.in_(old)))
        await db.commit()
        removed += len(old)
