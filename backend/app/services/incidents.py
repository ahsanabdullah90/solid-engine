from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import traceback as tb_lib
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import REPO_ROOT, settings
from app.db.models import Project, WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.session import AsyncSessionLocal
from app.paths import CRASH_LOG
from app.services.event_bus import publish_event
from app.services.privacy import hide_private_numbers

logger = logging.getLogger("solid_engine.incidents")

DEFAULT_CRASH_LOG_PATH = CRASH_LOG

_ANTHROPIC_KEY_RE = re.compile(r"sk-ant-[A-Za-z0-9\-_]+")
_GENERIC_SK_KEY_RE = re.compile(r"sk-[A-Za-z0-9\-_]{12,}")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9\._\-]+", re.IGNORECASE)
_URL_CREDS_RE = re.compile(r"(postgresql(?:\+\w+)?|redis)://([^:/@\s]+):([^@\s]+)@")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
# A folder or file on this PC, up to a double quote or the line's end: names can hold spaces
# and apostrophes. One that starts after a single quote ends at the last single quote.
# Outside Windows any absolute path of two or more parts counts; a web address (a letter,
# colon or slash stands before it), a "**/" pattern and the app's own /api and /ws routes do not.
_PATH_START = (
    r"""(?:(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\[\w.?$-]+\\"""
    r"""|(?<![\w./:>\\-])(?<!\*\*)/(?!(?:api|ws)/)[^/\n\s"'<>|*?]+/)"""
)
_PATH_REST = r"""[^\n"<>|*?]*"""
_PATH_RE = re.compile(f"(?<='){_PATH_START}{_PATH_REST}(?=')|{_PATH_START}{_PATH_REST}")
_PATH_SUFFIX_RE = re.compile(r"\.[A-Za-z0-9]{1,5}(?=\s*[),:;\]]?\s*$)")

# What may be shared of an incident's context. A list, not a filter: a key that is not here
# shows "[left out]", so a new one cannot give a name away.
SHARED_KEYS = frozenset(
    {
        "asset_id",
        "count",
        "dependency",
        "job",
        "marker",
        "method",
        "operation",
        "provider",
        "retries",
        "root_id",
        "skipped_folders",
    }
)
LEFT_OUT = "[left out]"
# Private names used in an incident's message, kept in its context for the shared view.
NAMES_KEY = "private_names"
# Where rows written before held names and paths.
_OLD_NAME_KEYS = ("examples", "filename", "path", "paths", "root_path", "schedule", "target")


def _hide_path(found: re.Match[str]) -> str:
    """Only the kind of file is left: a folder or file name can say who and what."""
    suffix = _PATH_SUFFIX_RE.search(found[0])
    return f"[path]{suffix[0] if suffix else ''}"


def _hide_paths(text: str) -> str:
    # The app's own code keeps its place, or a traceback says nothing. Only the folder itself:
    # another folder whose name begins with it is a private path like any other.
    for root in {str(REPO_ROOT), REPO_ROOT.as_posix()}:
        text = re.sub(re.escape(root) + r"""(?=[\\/]|["'\n]|$)""", "<app>", text)
    return _PATH_RE.sub(_hide_path, text)


def _hide_names(text: str, names: Iterable[str]) -> str:
    """Longest first, so that a name inside another does not leave the rest of it behind."""
    for name in sorted({n for n in names if len(n) > 1}, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "[name]", text, flags=re.IGNORECASE)
    return text


def redact_sensitive_text(text: str | None) -> str:
    """Strip API keys, DB/Redis passwords, Bearer tokens, and PII patterns from text.

    For what the app keeps and shows on this PC: folders stay, they may be the only record of
    which files were hit.
    """
    if not text:
        return ""
    cleaned = str(text)
    for secret in (settings.deepseek_api_key, settings.anthropic_api_key):
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED_API_KEY]")
    cleaned = _ANTHROPIC_KEY_RE.sub("[REDACTED_API_KEY]", cleaned)
    cleaned = _GENERIC_SK_KEY_RE.sub("[REDACTED_API_KEY]", cleaned)
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _URL_CREDS_RE.sub(r"\1://\2:[REDACTED]@", cleaned)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    cleaned = _CARD_RE.sub("[REDACTED_CARD]", cleaned)
    return cleaned


def redact_for_sharing(text: str | None, names: Iterable[str] = ()) -> str:
    """For text made to be shown to others: folders, private names and numbers go too."""
    return hide_private_numbers(_hide_names(_hide_paths(redact_sensitive_text(text)), names))


def _names_in(ctx: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in (NAMES_KEY, *_OLD_NAME_KEYS):
        value = ctx.get(key)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and not item.startswith("/api/"):
                found += [item, item.replace("\\", "/").rsplit("/", 1)[-1]]
    return found


def shared_view(incident: dict[str, Any], names: Iterable[str] = ()) -> dict[str, Any]:
    """The parts of an incident that may be copied into a bug report.

    ``names`` are the watched folders and projects of this PC.
    """
    ctx = incident.get("context") or {}
    private = [*names, *_names_in(ctx)]
    shared: dict[str, Any] = {}
    for key, value in ctx.items():
        if key == NAMES_KEY:
            continue
        route = key == "path" and isinstance(value, str) and value.startswith("/api/")
        if (key in SHARED_KEYS or route) and not isinstance(value, (dict, list)):
            clean = isinstance(value, str)
            shared[key] = redact_for_sharing(value, private) if clean else value
        else:
            shared[redact_for_sharing(str(key), private)] = LEFT_OUT
    trace = incident.get("traceback")
    return {
        "message": redact_for_sharing(incident.get("message"), private),
        "traceback": redact_for_sharing(trace, private) if trace else None,
        "context": shared,
    }


_known_names: set[str] = set()


async def private_names(db: AsyncSession | None = None) -> set[str]:
    """The names of the watched folders and projects. When the database does not answer, the
    ones seen before."""
    query = union_all(select(WatchedRoot.name), select(Project.name))
    try:
        async with asyncio.timeout(2):
            if db is not None:
                _known_names.update((await db.scalars(query)).all())
            else:
                async with AsyncSessionLocal() as session:
                    _known_names.update((await session.scalars(query)).all())
    except Exception as exc:
        logger.debug("The folder names could not be read: %s", type(exc).__name__)
    return set(_known_names)


def sanitize_context(
    ctx: dict[str, Any] | None, clean: Callable[[str], str] = redact_sensitive_text
) -> dict[str, Any]:
    """Recursively redact sensitive strings inside an incident context payload."""
    if not ctx:
        return {}

    def _clean(val: Any) -> Any:
        if isinstance(val, str):
            return clean(val)
        if isinstance(val, dict):
            return {clean(str(k)): _clean(v) for k, v in val.items()}
        if isinstance(val, list):
            return [_clean(item) for item in val]
        return val

    return {clean(str(k)): _clean(v) for k, v in ctx.items()}


def append_crash_log_entry(
    record: dict[str, Any],
    log_path: Path | None = None,
    max_bytes: int = 5 * 1024 * 1024,
    names: Iterable[str] = (),
) -> Path | None:
    """Append a redacted crash record to the rotating offline JSONL crash log."""
    target = log_path or DEFAULT_CRASH_LOG_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_size >= max_bytes:
            backup = target.with_suffix(".jsonl.1")
            if backup.exists():
                backup.unlink()
            target.replace(backup)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**record, **shared_view(record, names)}, default=str) + "\n")
        return target
    except Exception as exc:  # pragma: no cover - defensive offline fallback
        logger.debug("Failed writing crash_report.jsonl at %s: %s", target, exc)
        return None


def format_bug_report_markdown(
    incident: dict[str, Any],
    health: dict[str, Any] | None = None,
) -> str:
    """Format an incident into the standardized, redacted Solid Engine Bug Report."""
    inc_id = incident.get("id", "unknown")
    ts = incident.get("created_at") or datetime.now(UTC).isoformat()
    service = incident.get("service", "unknown")
    severity = incident.get("severity", "ERROR")
    error_code = incident.get("error_code", "UNSPECIFIED")
    shared = shared_view(incident)
    message = shared["message"] or "No message provided."
    trace = (shared["traceback"] or "No traceback captured.").strip()

    health_summary = "unknown"
    if health:
        parts = [f"{k}={v}" for k, v in health.items() if v is not None]
        if parts:
            health_summary = " | ".join(parts)

    ctx = shared["context"]
    if incident.get("retry_count") is not None and "retries" not in ctx:
        ctx["retries"] = incident["retry_count"]
    ctx_summary = ", ".join(f"{k}={v}" for k, v in ctx.items()) if ctx else "none"

    return (
        "### Solid Engine Bug Report\n"
        f"- **Incident ID:** `{inc_id}`\n"
        f"- **Timestamp (UTC):** `{ts}`\n"
        f"- **Service / Severity:** `{service}` / `{severity}`\n"
        f"- **Error Code:** `{error_code}`\n"
        f"- **System Health:** `{health_summary}`\n"
        f"- **Context:** `{ctx_summary}`\n"
        f"- **What Happened:** {message}\n"
        "- **Sanitized Traceback / Logs:**\n"
        "  ```text\n"
        f"  {trace}\n"
        "  ```"
    )


class CircuitOpenError(RuntimeError):
    """Raised when an external dependency circuit breaker is currently open."""


class CircuitBreaker:
    """Short-lived per-dependency circuit breaker to prevent tight retry storms."""

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 60.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def is_open(self, name: str) -> bool:
        until = self._open_until.get(name)
        if until is None:
            return False
        if time.monotonic() >= until:
            self._open_until.pop(name, None)
            self._failures.pop(name, None)
            return False
        return True

    def check(self, name: str) -> None:
        if self.is_open(name):
            raise CircuitOpenError(f"Circuit breaker open for dependency '{name}'.")

    def record_success(self, name: str) -> None:
        self._failures.pop(name, None)
        self._open_until.pop(name, None)

    def record_failure(self, name: str) -> bool:
        """Record a failure; returns True only on the transition that opens the circuit."""
        if self.is_open(name):
            return False
        count = self._failures.get(name, 0) + 1
        self._failures[name] = count
        if count >= self.failure_threshold:
            self._open_until[name] = time.monotonic() + self.cooldown_seconds
            return True
        return False

    def reset(self, name: str | None = None) -> None:
        if name is None:
            self._failures.clear()
            self._open_until.clear()
        else:
            self._failures.pop(name, None)
            self._open_until.pop(name, None)


circuit_breakers = CircuitBreaker()

OUTAGE_SEVERITY = {
    "postgres": IncidentSeverity.CRITICAL,
    "redis": IncidentSeverity.CRITICAL,
    "gpu": IncidentSeverity.WARNING,
}


async def report_outage(dependency: str, service: str, exc: Exception) -> None:
    """Count a failure of postgres, redis or gpu. One incident when its breaker opens, none after."""
    if circuit_breakers.record_failure(dependency):
        await record_incident(
            service=service,
            severity=OUTAGE_SEVERITY.get(dependency, IncidentSeverity.WARNING),
            error_code=f"{dependency.upper()}_OUTAGE",
            message=(
                f"{dependency} keeps failing. The app retries automatically and falls back where it can: {exc}"
            ),
            exc=exc,
            context={"dependency": dependency},
        )


def report_recovery(dependency: str) -> None:
    circuit_breakers.record_success(dependency)


def serialize_incident(inc: SystemIncident, names: Iterable[str] = ()) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": str(inc.id),
        "service": inc.service,
        "severity": inc.severity.value
        if isinstance(inc.severity, IncidentSeverity)
        else str(inc.severity),
        "error_code": inc.error_code,
        "message": inc.message,
        "traceback": inc.traceback,
        "context": inc.context or {},
        "retry_count": inc.retry_count,
        "created_at": inc.created_at.isoformat() if inc.created_at else None,
        "resolved_at": inc.resolved_at.isoformat() if inc.resolved_at else None,
    }
    shared = shared_view(record, names)
    record["context"] = {k: v for k, v in record["context"].items() if k != NAMES_KEY}
    return {**record, "shared": shared}


async def record_incident(
    *,
    service: str,
    severity: IncidentSeverity | str,
    error_code: str,
    message: str,
    exc: BaseException | None = None,
    traceback_text: str | None = None,
    context: dict[str, Any] | None = None,
    retry_count: int = 0,
    db: AsyncSession | None = None,
    log_path: Path | None = None,
    names: Iterable[str] = (),
) -> dict[str, Any]:
    """Record a bounded incident to Layer 2 JSONL, Layer 1 PostgreSQL, and live WS notifications.

    ``names`` are the private names (files, folders) that the message or the error uses: the
    crash log and the bug report leave them out. On this PC's own Alerts page they stay.
    """
    sev = (
        severity
        if isinstance(severity, IncidentSeverity)
        else IncidentSeverity(str(severity).upper())
    )
    sanitized_msg = redact_sensitive_text(message)[:2000]
    raw_tb = traceback_text
    if raw_tb is None and exc is not None:
        raw_tb = "".join(tb_lib.format_exception(type(exc), exc, exc.__traceback__))
    sanitized_tb = redact_sensitive_text(raw_tb)[:8000] if raw_tb else None
    sanitized_ctx = sanitize_context(context)
    if private := [str(name) for name in names if name]:
        sanitized_ctx[NAMES_KEY] = private

    inc_id = uuid.uuid4()
    created_at = datetime.now(UTC)
    record: dict[str, Any] = {
        "id": str(inc_id),
        "service": service,
        "severity": sev.value,
        "error_code": error_code,
        "message": sanitized_msg,
        "traceback": sanitized_tb,
        "context": sanitized_ctx,
        "retry_count": retry_count,
        "created_at": created_at.isoformat(),
        "resolved_at": None,
    }

    # Layer 2: always append to offline rotating JSONL fallback
    # The names are read in a session of their own, never through the caller's: that would save the
    # caller's unfinished rows early, or break its connection when the time limit cuts the read.
    append_crash_log_entry(record, log_path=log_path, names=await private_names())

    # Layer 1: best-effort PostgreSQL persistence
    try:
        if db is not None:
            row = SystemIncident(
                id=inc_id,
                service=service,
                severity=sev,
                error_code=error_code,
                message=sanitized_msg,
                traceback=sanitized_tb,
                context=sanitized_ctx,
                retry_count=retry_count,
                created_at=created_at,
            )
            db.add(row)
            await db.commit()
        else:
            async with AsyncSessionLocal() as session:
                row = SystemIncident(
                    id=inc_id,
                    service=service,
                    severity=sev,
                    error_code=error_code,
                    message=sanitized_msg,
                    traceback=sanitized_tb,
                    context=sanitized_ctx,
                    retry_count=retry_count,
                    created_at=created_at,
                )
                session.add(row)
                await session.commit()
    except Exception as db_exc:
        logger.warning("Incident DB persist failed (offline crash log retained): %s", db_exc)

    # Live WebSocket alert for actionable errors
    if sev in (IncidentSeverity.ERROR, IncidentSeverity.CRITICAL):
        await publish_event(
            "SYSTEM_INCIDENT",
            f"[{service}] {error_code}",
            sanitized_msg,
            severity="error",
            payload={
                "incident_id": str(inc_id),
                "service": service,
                "error_code": error_code,
                "severity": sev.value,
            },
        )

    return record
