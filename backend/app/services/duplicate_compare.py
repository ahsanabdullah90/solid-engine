from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.db.models import Asset, DuplicateGroup, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.graph.nodes import detect_sensitivity
from app.services.cost_guard import estimate_call_usd, reserve_cloud_call, settle_cloud_call
from app.services.incidents import circuit_breakers
from app.services.llm_clients import COMPARE_MAX_TOKENS, compare_near_duplicates_with_claude
from app.services.local_ai import current_model, local_ai_ready
from app.services.local_vlm_client import compare_locally
from app.services.privacy import (
    SENSITIVE_PATTERNS,
    cloud_filename,
    linked_to_private_category,
    needs_cloud_consent,
)
from app.services.workload import heavy_lock

logger = logging.getLogger("solid_engine.duplicate_compare")

METHODS = ("saved", "claude", "local_ai", "plain")
MAX_OTHERS = 2  # the canonical file is compared with up to 2 others
PREVIEW_CHARS = 3000
_MARK = "[[solid-compare:"
_MARK_END = "]]"


# ---------------------------------------------------------------- saved summaries
def pack_summary(text: str, meta: dict[str, Any]) -> str:
    """Summary text plus a hidden footer (fingerprint, method, keep, rationale) in one column."""
    return f"{text}\n\n{_MARK}{json.dumps(meta, separators=(',', ':'))}{_MARK_END}"


def unpack_summary(stored: str | None) -> tuple[str | None, dict[str, Any] | None]:
    """Split a stored summary into its readable text and its footer (None for older summaries)."""
    if not stored:
        return None, None
    head, sep, tail = stored.rpartition(_MARK)
    if not sep or not tail.endswith(_MARK_END):
        return stored, None
    try:
        meta = json.loads(tail[: -len(_MARK_END)])
    except ValueError:
        return stored, None
    return head.rstrip(), meta if isinstance(meta, dict) else None


def fingerprint(assets: list[Asset]) -> str:
    """Changes when any compared file is replaced, edited or swapped for another member."""
    parts = [
        f"{a.id}|{a.sha256}|{a.size_bytes}|{a.file_modified_at}"
        for a in sorted(assets, key=lambda x: str(x.id))
    ]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:24]


# ---------------------------------------------------------------- privacy
def check_cloud_diff_privacy(
    assets_with_roots: list[tuple[Asset, WatchedRoot | None]],
) -> list[str]:
    """Return privacy block reasons if any asset is local_only or matches sensitive patterns."""
    reasons: list[str] = []
    for asset, root in assets_with_roots:
        is_local = bool(root.local_only) if root else False
        preview = asset.extracted_text_preview or ""
        if needs_cloud_consent(asset.ext, preview, settings.cloud_consent_min_text_chars):
            reasons.append(f"{asset.filename} (needs your OK)")
            continue
        if detect_sensitivity(asset.full_path, asset.filename, preview, is_local):
            if is_local:
                reasons.append(f"{asset.filename} (local_only root)")
            else:
                match = SENSITIVE_PATTERNS.search(f"{asset.full_path}\n{asset.filename}\n{preview}")
                tag = match.group(0) if match else "sensitive content"
                reasons.append(f"{asset.filename} ({tag})")
    return reasons


# ---------------------------------------------------------------- plain comparison (no AI)
def _human_size(n: int) -> str:
    size = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} bytes" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} bytes"


def _day(value: datetime | None) -> str:
    return value.strftime("%d %b %Y") if value else "unknown date"


def _clip(line: str, width: int = 70) -> str:
    line = " ".join(line.split())
    return line if len(line) <= width else line[: width - 1] + "..."


def _text_sentence(a: Asset, b: Asset) -> str:
    pa = (a.extracted_text_preview or "")[:PREVIEW_CHARS]
    pb = (b.extracted_text_preview or "")[:PREVIEW_CHARS]
    if not pa.strip() or not pb.strip():
        return "There is no readable text to compare."
    ratio = difflib.SequenceMatcher(None, pa, pb, autojunk=False).ratio()
    removed: list[str] = []
    added: list[str] = []
    for line in difflib.unified_diff(pa.splitlines(), pb.splitlines(), lineterm="", n=0):
        if line.startswith(("---", "+++", "@@")) or not line[1:].strip():
            continue
        (removed if line.startswith("-") else added).append(_clip(line[1:]))
    sentence = f"The text is {round(ratio * 100)}% the same."
    if added or removed:
        sentence += (
            f" {len(removed)} line(s) only in the first file, {len(added)} only in the other."
        )
        if removed:
            sentence += f' First file has: "{removed[0]}".'
        if added:
            sentence += f' Other file has: "{added[0]}".'
    return sentence


def plain_comparison(canonical: Asset, others: list[Asset]) -> dict[str, str]:
    """Readable summary without any AI: text differences plus size, date, folder and name."""
    sentences: list[str] = []
    for other in others:
        facts: list[str] = []
        if canonical.filename != other.filename:
            facts.append(f'named "{other.filename}" instead of "{canonical.filename}"')
        folder_a, folder_b = os.path.dirname(canonical.full_path), os.path.dirname(other.full_path)
        if folder_a != folder_b:
            facts.append(f"kept in {folder_b or 'another folder'}")
        if canonical.size_bytes != other.size_bytes:
            facts.append(f"{_human_size(other.size_bytes)} vs {_human_size(canonical.size_bytes)}")
        if canonical.file_modified_at != other.file_modified_at:
            facts.append(
                f"changed {_day(other.file_modified_at)} vs {_day(canonical.file_modified_at)}"
            )
        lead = f"{other.filename}: " + (
            "; ".join(facts) if facts else "same name, place, size and date"
        )
        sentences.append(f"{lead}. {_text_sentence(canonical, other)}")
    return {
        "diff_summary": " ".join(sentences),
        "recommended_keep": canonical.filename,
        "rationale": (
            f"{canonical.filename} ranks best by place, name and date, so it is the suggested "
            "copy to keep."
        ),
    }


# ---------------------------------------------------------------- AI levels
def _file_payload(asset: Asset, limit: int = PREVIEW_CHARS) -> dict[str, Any]:
    return {
        "filename": cloud_filename(asset.filename),
        "modified_at": str(asset.file_modified_at),
        "preview": (asset.extracted_text_preview or "")[:limit],
    }


def _normalise(raw: dict[str, Any], canonical: Asset, others: list[Asset]) -> dict[str, str] | None:
    """Keep only a usable summary; map A/B to the file name (A is always the canonical file)."""
    summary = raw.get("diff_summary") if isinstance(raw, dict) else None
    if not isinstance(summary, str) or not summary.strip():
        return None
    keep = str(raw.get("recommended_keep") or "A").strip().upper()
    keep_name = others[0].filename if keep == "B" else canonical.filename
    return {
        "diff_summary": summary.strip(),
        "recommended_keep": keep_name,
        "rationale": str(raw.get("rationale") or "")[:400],
    }


async def _ask_claude_about(
    file_a: dict[str, Any], file_b: dict[str, Any]
) -> dict[str, Any] | None:
    """One paid comparison inside the daily spending limit; None when it may not be made."""
    if circuit_breakers.is_open("claude"):
        return None
    model = settings.claude_model
    chars = len(json.dumps([file_a, file_b], default=str))
    # Its own session: a refused reservation rolls back, which would expire the caller's rows.
    async with AsyncSessionLocal() as spend_db:
        reservation = await reserve_cloud_call(
            spend_db,
            provider="claude",
            model=model,
            estimated_usd=estimate_call_usd("claude", model, chars, COMPARE_MAX_TOKENS),
        )
        if reservation is None:
            return None
        try:
            raw, in_tok, out_tok = await compare_near_duplicates_with_claude(
                file_a=file_a, file_b=file_b
            )
        except Exception:
            await settle_cloud_call(
                spend_db,
                reservation,
                provider="claude",
                model=model,
                input_tokens=0,
                output_tokens=0,
                failed=True,
            )
            raise
        await settle_cloud_call(
            spend_db,
            reservation,
            provider="claude",
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
    return raw


async def _compare_with_claude(canonical: Asset, others: list[Asset]) -> dict[str, str] | None:
    summaries: list[str] = []
    first: dict[str, str] | None = None
    for other in others:
        raw = await _ask_claude_about(_file_payload(canonical), _file_payload(other))
        if raw is None:
            return None
        result = _normalise(raw, canonical, [other])
        if result is None:
            return None
        first = first or result
        summaries.append(result["diff_summary"])
    if first is None:
        return None
    return {**first, "diff_summary": " ".join(summaries)}


async def _compare_with_local_ai(canonical: Asset, others: list[Asset]) -> dict[str, str] | None:
    model = await current_model()
    if not await local_ai_ready(model) or heavy_lock.locked():
        return None
    async with heavy_lock:
        raw = await compare_locally(
            file_a=_file_payload(canonical, 2000),
            file_b=_file_payload(others[0], 2000),
            model=model,
        )
    return _normalise(raw, canonical, others[:1]) if raw else None


# ---------------------------------------------------------------- orchestration
async def _load_members(
    db: AsyncSession, group: DuplicateGroup
) -> tuple[Asset, list[Asset]] | None:
    ids = [m.asset_id for m in group.members]
    found = {a.id: a for a in (await db.scalars(select(Asset).where(Asset.id.in_(ids)))).all()}
    ordered = [found[i] for i in ids if i in found]
    if len(ordered) < 2:
        return None
    canonical = found.get(group.canonical_asset_id) if group.canonical_asset_id else None
    canonical = canonical or ordered[0]
    others = [a for a in ordered if a.id != canonical.id][:MAX_OTHERS]
    return canonical, others


async def compare_group(db: AsyncSession, group_id: Any) -> dict[str, Any] | None:
    """Summarise what differs in a duplicate group, using the best level available.

    Order: saved summary -> Claude Haiku (normal files only) -> local AI -> plain summary.
    Returns None when the group (or two of its files) does not exist.
    """
    group = await db.scalar(
        select(DuplicateGroup)
        .where(DuplicateGroup.id == group_id)
        .options(selectinload(DuplicateGroup.members))
    )
    if not group:
        return None
    members = await _load_members(db, group)
    if members is None:
        return None
    canonical, others = members
    chosen = [canonical, *others]
    fp = fingerprint(chosen)

    text, meta = unpack_summary(group.diff_summary)
    if text and meta and meta.get("fp") == fp:
        return {
            "group_id": str(group.id),
            "method": "saved",
            "original_method": meta.get("method"),
            "private": bool(meta.get("private")),
            "analysis": {
                "diff_summary": text,
                "recommended_keep": meta.get("keep"),
                "rationale": meta.get("rationale"),
            },
        }

    # Any private member keeps the whole group away from the cloud.
    root_ids = {a.root_id for a in chosen}
    roots = {
        r.id: r for r in (await db.scalars(select(WatchedRoot).where(WatchedRoot.id.in_(root_ids))))
    }
    private = bool(check_cloud_diff_privacy([(a, roots.get(a.root_id)) for a in chosen]))
    if not private:
        private = any([await linked_to_private_category(db, a.id) for a in chosen])

    result: dict[str, str] | None = None
    method = "plain"
    if not private and settings.anthropic_api_key:
        try:
            result = await _compare_with_claude(canonical, others)
            method = "claude"
        except Exception:
            logger.warning("Claude comparison failed; trying the next level", exc_info=True)
            result = None
    if result is None:
        try:
            result = await _compare_with_local_ai(canonical, others)
            method = "local_ai"
        except Exception:
            logger.warning("Local AI comparison failed; using the plain summary", exc_info=True)
            result = None
    if result is None:
        result = plain_comparison(canonical, others)
        method = "plain"

    group.diff_summary = pack_summary(
        result["diff_summary"],
        {
            "fp": fp,
            "method": method,
            "keep": result["recommended_keep"],
            "rationale": result["rationale"],
            "private": private,
        },
    )
    await db.commit()
    return {"group_id": str(group.id), "method": method, "private": private, "analysis": result}
