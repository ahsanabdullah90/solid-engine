"""Turn plain rows into the baseline report, and compare two reports.

The report is made so that nothing about a person's files can get into it: every word in it is
either written here or has passed a fixed list or a strict shape. Anything else becomes "other".
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any

from tools.trial_copy.core import KINDS

OTHER = "other"
_KNOWN_TYPES = {ext: kind for kind, exts in KINDS.items() for ext in exts}
_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
_JOB_NAME = re.compile(r"[a-z][a-z0-9_]{2,63}")
_EXCEPTION = re.compile(r"[A-Z][A-Za-z]{2,60}(Error|Exception|Exit|Interrupt|Failure)|[0-9]{3}")


@dataclass(frozen=True)
class FileRow:
    """What is read about one file. There is no name, path or text in it on purpose."""

    ext: str
    size: int
    status: str
    private_found: bool | None
    read_complete: bool | None
    read_text_complete: bool | None
    skipped: tuple[str, ...] = ()
    local_only_folder: bool = False
    held_back: str | None = None  # one of HELD_BACK, or None when its text may go to the cloud


HELD_BACK = ("not read yet", "looks private", "not read in full")


@dataclass
class Rows:
    files: list[FileRow] = field(default_factory=list)
    incidents: list[tuple[str, int]] = field(default_factory=list)  # (code, how many)
    jobs: list[tuple[str, str, int, str | None, str | None]] = field(default_factory=list)
    # (job name, result, milliseconds, file id, error)
    duplicates: list[tuple[str, str, int]] = field(default_factory=list)  # (kind, state, files)
    search_ms: list[int] = field(default_factory=list)
    database_bytes: int = 0
    folder_bytes: dict[str, int] = field(default_factory=dict)


def _fixed(value: str, shape: re.Pattern[str]) -> str:
    return value if shape.fullmatch(value) else OTHER


def _known(value: str, allowed: Collection[str]) -> str:
    return value if value in allowed else OTHER


def _times(values: Iterable[int]) -> dict[str, int]:
    found = sorted(values)
    if not found:
        return {"count": 0}
    return {
        "count": len(found),
        "median_ms": int(statistics.median(found)),
        "slowest_ms": found[-1],
        "total_ms": sum(found),
    }


def _files(
    rows: list[FileRow], reasons: Collection[str], states: Collection[str]
) -> dict[str, Any]:
    kinds: dict[str, dict[str, int]] = {}
    types: dict[str, dict[str, int]] = {}
    for row in rows:
        ext = row.ext.lower()
        ext = ext if ext.startswith(".") or not ext else f".{ext}"
        kind = _KNOWN_TYPES.get(ext, OTHER)
        label = ext.lstrip(".") if ext in _KNOWN_TYPES else OTHER
        for table, key in ((kinds, kind), (types, label)):
            entry = table.setdefault(key, {"files": 0, "bytes": 0})
            entry["files"] += 1
            entry["bytes"] += row.size
    return {
        "total": {"files": len(rows), "bytes": sum(r.size for r in rows)},
        "by_kind": kinds,
        "by_type": types,
        "by_status": dict(Counter(_known(r.status, states) for r in rows)),
        "reading": {
            "read_in_full": sum(r.read_complete is True for r in rows),
            "something_left_out": sum(r.read_complete is False for r in rows),
            "not_read_yet": sum(r.read_complete is None for r in rows),
            "all_text_read": sum(r.read_text_complete is True for r in rows),
            "left_out_by_reason": dict(
                Counter(_known(x, reasons) for r in rows for x in set(r.skipped))
            ),
        },
        "cloud": {
            "in_local_only_folders": sum(r.local_only_folder for r in rows),
            "held_back": dict(Counter(_known(r.held_back, HELD_BACK) for r in rows if r.held_back)),
        },
        "private": {
            "found": sum(r.private_found is True for r in rows),
            "none_found": sum(r.private_found is False for r in rows),
            "not_checked": sum(r.private_found is None for r in rows),
        },
    }


def build(
    rows: Rows,
    *,
    reasons: Collection[str],
    states: Collection[str],
    match_kinds: Collection[str],
    group_states: Collection[str],
    version: str,
    computer: str,
    taken_at: str,
) -> dict[str, Any]:
    by_job: dict[str, list[tuple[str, int, str | None]]] = {}
    per_file: Counter[str] = Counter()
    for name, result, ms, file_id, error in rows.jobs:
        by_job.setdefault(_fixed(name, _JOB_NAME), []).append((result, ms, error))
        if file_id:
            per_file[file_id] += ms
    incidents: Counter[str] = Counter()
    for code, count in rows.incidents:
        incidents[_fixed(code, _ERROR_CODE)] += count
    steps = {}
    failures: Counter[str] = Counter()
    for name, runs in by_job.items():
        steps[name] = _times(ms for _, ms, _ in runs) | {
            "failed": sum(result == "failed" for result, _, _ in runs)
        }
        failures.update(_fixed(error, _EXCEPTION) for _, _, error in runs if error)
    duplicates: dict[str, dict[str, int]] = {}
    for kind, state, files in rows.duplicates:
        key = f"{_known(kind, match_kinds)} {_known(state, group_states)}"
        entry = duplicates.setdefault(key, {"groups": 0, "files": 0})
        entry["groups"] += 1
        entry["files"] += files
    return {
        "about": {"version": version, "computer": computer, "taken_at": taken_at},
        "files": _files(rows.files, reasons, states),
        "errors": {"incidents_by_code": dict(incidents), "failed_jobs_by_error": dict(failures)},
        "duplicates": duplicates,
        "time": {
            "per_file": _times(per_file.values()),
            "per_step": steps,
            "search_by_words": _times(rows.search_ms),
        },
        "size": {"database_bytes": rows.database_bytes, "folders_bytes": dict(rows.folder_bytes)},
    }


def flatten(report: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in report.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            found.update(flatten(value, name))
        else:
            found[name] = value
    return found


def render(report: dict[str, Any]) -> str:
    lines = ["# Solid Engine baseline", "", "| Measure | Value |", "| --- | --- |"]
    lines += [f"| {name} | {value} |" for name, value in flatten(report).items()]
    return "\n".join(lines) + "\n"


def compare(before: dict[str, Any], after: dict[str, Any]) -> str:
    old, new = flatten(before), flatten(after)
    lines = ["| Measure | Before | After | Change |", "| --- | --- | --- | --- |"]
    for name in list(old) + [n for n in new if n not in old]:
        a, b = old.get(name), new.get(name)
        # A count that one report does not list is nought there.
        if isinstance(a, int) or isinstance(b, int):
            a, b = a or 0, b or 0
        change = f"{b - a:+d}" if isinstance(a, int) and isinstance(b, int) else ""
        lines.append(
            f"| {name} | {'-' if a is None else a} | {'-' if b is None else b} | {change} |"
        )
    return "\n".join(lines) + "\n"
