"""Shared checks for what an AI model says about a file (cloud or local output is untrusted)."""

from __future__ import annotations

import json
from typing import Any

VALID_TARGET_TYPES = ("PROJECT", "CATEGORY", "NONE")
SUMMARY_MAX_CHARS = 300

# How a result was produced. Stored in graph state and proposal payloads.
SORT_METHODS = ("rule", "cache", "deepseek", "claude", "local_ai", "guess")


def _empty(summary: str = "", rationale: str | None = None) -> dict[str, Any]:
    return {
        "target_type": "NONE",
        "target_id": None,
        "confidence": 0.0,
        "summary": summary,
        "tags": [],
        "suggested_move_folder": None,
        "rationale": rationale,
    }


def _confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return min(1.0, max(0.0, number))


def normalize_classification(raw: Any, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """A safe, well-formed result: the target must be one of the offered candidates."""
    if not isinstance(raw, dict):
        return _empty()
    target_type = raw.get("target_type")
    target_id = raw.get("target_id")
    known = {(c.get("target_type"), str(c.get("target_id"))) for c in candidates}
    if (
        target_type not in ("PROJECT", "CATEGORY")
        or target_id is None
        or (target_type, str(target_id).strip()) not in known
    ):
        target_type, target_id = "NONE", None
    else:
        target_id = str(target_id).strip()

    summary = raw.get("summary")
    folder = raw.get("suggested_move_folder")
    rationale = raw.get("rationale")
    tags = raw.get("tags")
    return {
        "target_type": target_type,
        "target_id": target_id,
        "confidence": _confidence(raw.get("confidence")),
        "summary": summary[:SUMMARY_MAX_CHARS] if isinstance(summary, str) else "",
        "tags": [str(t)[:40] for t in tags[:5]] if isinstance(tags, list) else [],
        "suggested_move_folder": folder if isinstance(folder, str) and folder.strip() else None,
        "rationale": rationale[:SUMMARY_MAX_CHARS] if isinstance(rationale, str) else None,
    }


def candidates_fingerprint(candidates: list[dict[str, Any]]) -> str:
    """Short hash of the projects/categories on offer, so cached answers go stale when they change."""
    import hashlib

    rows = sorted(
        (
            {
                "t": c.get("target_type"),
                "i": str(c.get("target_id")),
                "n": c.get("name"),
                "k": sorted(str(k) for k in (c.get("keywords") or [])),
                "f": c.get("canonical_folder"),
                # A name that may no longer be sent makes another question: ask again.
                **({"p": True} if c.get("private") else {}),
            }
            for c in candidates
        ),
        key=lambda r: (str(r["t"]), r["i"]),
    )
    encoded = json.dumps(rows, sort_keys=True).encode("utf-8")
    return hashlib.sha1(encoded, usedforsecurity=False).hexdigest()
