from __future__ import annotations

import asyncio
import fnmatch
import logging
import math
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    Category,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
)
from app.db.models_rules import SmartRule
from app.services.embeddings import active_model
from app.services.executor import MoveConflictPolicy, _unique_destination
from app.services.privacy import detect_sensitivity

logger = logging.getLogger("solid_engine.learning")

# Words in file names that say nothing about what a file is about.
GENERIC_NAME_WORDS = frozenset(
    """jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june
    july august september october november december mon tue wed thu fri sat sun monday tuesday
    wednesday thursday friday saturday sunday the and for from with
    scan scanned scanner camscanner camera doc docx pdf txt jpg jpeg png document file
    copy final draft new old image img photo pic screenshot screen shot download downloads
    attachment untitled version ver rev page signed edited export whats whatsapp app dsc pxl
    vid video mvimg""".split()
)


def name_words(filename: str) -> set[str]:
    """Meaningful whole words in a file name (numbers, dates and generic words are dropped)."""
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", Path(filename).stem)
    words = (word.lower() for word in re.findall(r"[^\W\d_]+", stem))
    return {word for word in words if len(word) >= 3 and word not in GENERIC_NAME_WORDS}


def compute_weighted_centroid(
    weighted_vectors: list[tuple[list[float], float]],
) -> list[float] | None:
    """Compute an L2-normalized weighted average embedding vector (pure Python, zero extra deps)."""
    if not weighted_vectors:
        return None
    dim = len(weighted_vectors[0][0])
    if dim == 0:
        return None

    acc = [0.0] * dim
    total_weight = 0.0
    for vec, weight in weighted_vectors:
        if len(vec) != dim or weight <= 0:
            continue
        total_weight += weight
        for i, val in enumerate(vec):
            acc[i] += float(val) * weight

    if total_weight == 0.0:
        return None

    avg = [v / total_weight for v in acc]
    norm = math.sqrt(sum(v * v for v in avg))
    if norm == 0.0:
        return None
    return [round(v / norm, 7) for v in avg]


def rule_matches_file(
    *,
    path_prefix: str | None,
    filename_glob: str | None,
    ext: str | None,
    keyword_any: list[str],
    full_path: str,
    filename: str,
    file_ext: str,
    preview: str,
) -> bool:
    """Evaluate whether a single SmartRule matches a file's path, name, extension, and preview."""
    norm_path = full_path.replace("\\", "/").lower()

    if path_prefix:
        norm_prefix = path_prefix.replace("\\", "/").lower().rstrip("/")
        if not (norm_path == norm_prefix or norm_path.startswith(norm_prefix + "/")):
            return False

    if filename_glob and not fnmatch.fnmatch(filename.lower(), filename_glob.lower()):
        return False

    if ext and file_ext.lower() != ext.lower():
        return False

    if keyword_any:
        haystack = f"{filename} {preview[:2000]}".lower()
        if not any(kw.lower() in haystack for kw in keyword_any if kw):
            return False

    return bool(path_prefix or filename_glob or ext or keyword_any)


async def recompute_project_centroid(db: AsyncSession, project_id: uuid.UUID) -> bool:
    """Update Project.centroid_embedding from all linked assets (verified user links weighted 2x)."""
    project = await db.get(Project, project_id)
    if not project:
        return False

    model = await asyncio.to_thread(active_model)
    stmt = (
        select(Asset.embedding, AssetLink.verified_by_user)
        .join(AssetLink, AssetLink.asset_id == Asset.id)
        .where(
            AssetLink.target_type == LinkTargetType.PROJECT,
            AssetLink.target_id == project_id,
            Asset.embedding.is_not(None),
            Asset.status != AssetStatus.ARCHIVED,
            # Only vectors of the active search model can be averaged together.
            Asset.embedding_model == model,
        )
    )
    rows = (await db.execute(stmt)).all()
    weighted = [(list(emb), 2.0 if verified else 1.0) for emb, verified in rows if emb is not None]
    centroid = compute_weighted_centroid(weighted)
    if centroid is None:  # no linked file is left to learn from: forget what was learned
        if project.centroid_embedding is not None:
            project.centroid_embedding = None
            await db.commit()
        return False

    project.centroid_embedding = centroid
    await db.commit()
    return True


def find_first_matching_rule(
    rules: list[SmartRule],
    *,
    full_path: str,
    filename: str,
    ext: str,
    preview: str,
) -> SmartRule | None:
    """Return the highest-priority matching SmartRule without mutating DB state."""
    for rule in rules:
        words = rule.keyword_any or []
        learned = bool(getattr(rule, "created_from_feedback", False))
        if learned:
            # Learned rules need every one of their words, whole, in the file name itself.
            # Without words (rules made before this) they would match any file: never apply.
            if not words or not set(words) <= name_words(filename):
                continue
        if rule_matches_file(
            path_prefix=rule.path_prefix,
            filename_glob=rule.filename_glob,
            ext=rule.ext,
            keyword_any=[] if learned else words,
            full_path=full_path,
            filename=filename,
            file_ext=ext,
            preview=preview,
        ):
            return rule
    return None


async def disable_broad_learned_rules(db: AsyncSession) -> int:
    """Switch off learned rules from before file-name words were required."""
    rules = await db.scalars(
        select(SmartRule).where(
            SmartRule.created_from_feedback.is_(True), SmartRule.enabled.is_(True)
        )
    )
    broad = [rule for rule in rules.all() if not rule.keyword_any]
    for rule in broad:
        rule.enabled = False
    await db.commit()
    return len(broad)


async def match_smart_rules(
    db: AsyncSession,
    *,
    full_path: str,
    filename: str,
    ext: str,
    preview: str,
) -> dict[str, Any] | None:
    """Check enabled SmartRules in priority order; returns a high-confidence classification on hit."""
    rules = list(
        (
            await db.scalars(
                select(SmartRule)
                .where(SmartRule.enabled.is_(True))
                .order_by(SmartRule.priority.desc(), SmartRule.created_at.asc())
            )
        ).all()
    )

    rule = find_first_matching_rule(
        rules, full_path=full_path, filename=filename, ext=ext, preview=preview
    )
    if rule is not None:
        rule.hit_count += 1
        await db.commit()
        return {
            "target_type": rule.target_type.value,
            "target_id": str(rule.target_id),
            "confidence": 0.98,
            "summary": f"Matched SmartRule '{rule.name}'.",
            "tags": ["smart-rule"],
            "rule_id": str(rule.id),
            "suggested_move_folder": rule.auto_move_folder,
            "rationale": f"Deterministic SmartRule hit: {rule.name} (skipped LLM API call).",
        }
    return None


async def simulate_smart_rules(
    db: AsyncSession,
    *,
    root_id: uuid.UUID | None = None,
    rule_id: uuid.UUID | None = None,
    limit: int = 200,
    conflict_policy: MoveConflictPolicy = MoveConflictPolicy.RENAME_NEW,
) -> dict[str, Any]:
    """Dry-run SmartRule matching and move-conflict detection without touching DB or disk."""
    if rule_id is not None:
        single = await db.get(SmartRule, rule_id)
        rules = [single] if single and single.dismissed_at is None else []
    else:
        rules = list(
            (
                await db.scalars(
                    select(SmartRule)
                    .where(SmartRule.enabled.is_(True))
                    .order_by(SmartRule.priority.desc(), SmartRule.created_at.asc())
                )
            ).all()
        )

    asset_stmt = (
        select(Asset)
        .where(
            Asset.status.notin_(
                {AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED}
            )
        )
        .order_by(Asset.created_at.desc())
        .limit(limit)
    )
    if root_id is not None:
        asset_stmt = asset_stmt.where(Asset.root_id == root_id)
    assets = list((await db.scalars(asset_stmt)).all())

    policy_resolution_map = {
        MoveConflictPolicy.SKIP: "would_skip",
        MoveConflictPolicy.RENAME_NEW: "would_rename_new",
        MoveConflictPolicy.RENAME_EXISTING: "would_rename_existing",
        MoveConflictPolicy.QUARANTINE_EXISTING: "would_quarantine_existing",
    }

    matches: list[dict[str, Any]] = []
    for asset in assets:
        matched = find_first_matching_rule(
            rules,
            full_path=asset.full_path,
            filename=asset.filename,
            ext=asset.ext,
            preview=asset.extracted_text_preview or "",
        )
        if matched is None:
            continue

        proposed_dest: str | None = None
        resolved_dest: str | None = None
        has_conflict = False
        conflict_resolution = "none"

        if matched.auto_move_folder:
            target_dest = Path(matched.auto_move_folder).expanduser().resolve() / asset.filename
            proposed_dest = str(target_dest)
            src_resolved = Path(asset.full_path).resolve()
            if target_dest.exists() and target_dest != src_resolved:
                has_conflict = True
                conflict_resolution = policy_resolution_map[conflict_policy]
                if conflict_policy == MoveConflictPolicy.RENAME_NEW:
                    resolved_dest = str(_unique_destination(target_dest))

        item: dict[str, Any] = {
            "asset_id": str(asset.id),
            "filename": asset.filename,
            "source_path": asset.full_path,
            "rule_id": str(matched.id),
            "rule_name": matched.name,
            "target_type": matched.target_type.value,
            "target_id": str(matched.target_id),
            "proposed_move_destination": proposed_dest,
            "has_conflict": has_conflict,
            "conflict_resolution": conflict_resolution,
        }
        if resolved_dest is not None:
            item["resolved_destination"] = resolved_dest
        matches.append(item)

    return {
        "dry_run": True,
        "evaluated_assets": len(assets),
        "matched_count": len(matches),
        "conflict_policy": conflict_policy.value,
        "matches": matches,
    }


async def _arrival_paths(db: AsyncSession, assets: Sequence[Any]) -> dict[uuid.UUID, Path]:
    """Where each file first turned up: before any approved move, else where it is now."""
    paths = {asset.id: Path(asset.full_path) for asset in assets}  # anything with id and path
    moves = await db.execute(
        select(ActionProposal.asset_id, ActionProposal.payload)
        .where(
            ActionProposal.asset_id.in_(list(paths)),
            ActionProposal.status == ProposalStatus.EXECUTED,
            ActionProposal.action_type == ProposalActionType.MOVE,
        )
        .order_by(ActionProposal.created_at.desc())  # the earliest move is applied last
    )
    for asset_id, payload in moves.all():
        if payload.get("source_path"):
            paths[asset_id] = Path(payload["source_path"])
    return paths


async def learn_rule_from_feedback(
    db: AsyncSession,
    *,
    asset: Asset,
    target_type: LinkTargetType,
    target_id: uuid.UUID,
) -> SmartRule | None:
    """Suggest a rule when confirmed files from one folder share words in their names.

    The rule is created switched off; the user decides whether it may tag files on its own.
    """
    confirmed = list(
        (
            await db.scalars(
                select(Asset)
                .join(AssetLink, AssetLink.asset_id == Asset.id)
                .where(
                    AssetLink.target_type == target_type,
                    AssetLink.target_id == target_id,
                    AssetLink.verified_by_user.is_(True),
                    Asset.status != AssetStatus.ARCHIVED,
                    Asset.ext == asset.ext,
                )
            )
        ).all()
    )
    arrivals = await _arrival_paths(db, [*confirmed, asset])
    folder = arrivals[asset.id].parent
    words = name_words(arrivals[asset.id].name)

    shared: Counter[str] = Counter()
    for other in confirmed:
        if other.id != asset.id and arrivals[other.id].parent == folder:
            shared.update(words & name_words(arrivals[other.id].name))
    if not shared:
        return None
    keywords = sorted(word for word, count in shared.items() if count == max(shared.values()))
    if max(shared.values()) < 2:  # this file and two others
        return None
    return await offer_rule(db, folder, asset.ext, keywords, target_type, target_id)


async def offer_rule(
    db: AsyncSession,
    folder: Path,
    ext: str,
    keywords: list[str],
    target_type: LinkTargetType,
    target_id: uuid.UUID,
) -> SmartRule | None:
    """Keep a new suggested rule, switched off and waiting to be checked. One the owner has,
    or deleted before, is not made again."""
    existing = await db.scalars(
        select(SmartRule).where(
            SmartRule.path_prefix == str(folder),
            SmartRule.ext == (ext or None),
            SmartRule.target_type == target_type,
            SmartRule.target_id == target_id,
        )
    )
    if any(sorted(rule.keyword_any or []) == keywords for rule in existing.all()):
        return None
    if not await db.get(Project if target_type == LinkTargetType.PROJECT else Category, target_id):
        return None

    named = " and ".join(f"'{word}'" for word in keywords)
    name = f"{folder.name}: {ext or 'files'} named with {named}"[:200]
    if detect_sensitivity("", f"{folder.name} {' '.join(keywords)}", "", False):
        name = f"Files in this folder ({ext or 'any type'})"
    rule = SmartRule(
        name=name,
        priority=80,
        enabled=False,
        check_pending=True,
        path_prefix=str(folder),
        ext=ext or None,
        keyword_any=keywords,
        target_type=target_type,
        target_id=target_id,
        created_from_feedback=True,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


async def record_user_feedback(
    db: AsyncSession,
    *,
    asset: Asset,
    target_type: LinkTargetType,
    target_id: uuid.UUID,
) -> dict[str, Any]:
    """Call whenever a user links an Inbox file or approves a proposal to continuously improve accuracy."""
    centroid_updated = False
    if target_type == LinkTargetType.PROJECT:
        centroid_updated = await recompute_project_centroid(db, target_id)

    learned_rule = await learn_rule_from_feedback(
        db, asset=asset, target_type=target_type, target_id=target_id
    )
    return {
        "centroid_updated": centroid_updated,
        "learned_rule_id": str(learned_rule.id) if learned_rule else None,
        "learned_rule_name": learned_rule.name if learned_rule else None,
    }


async def learn_from_approval(db: AsyncSession, asset: Asset, proposal: ActionProposal) -> None:
    """An approved move confirms where the file belongs, the same as filing it by hand."""
    payload = proposal.payload or {}
    try:
        target_type = LinkTargetType(payload["target_type"])
        target_id = uuid.UUID(payload["target_id"])
    except (KeyError, ValueError, TypeError):
        return  # a proposal without a project or category teaches nothing

    link = await db.scalar(
        select(AssetLink).where(
            AssetLink.asset_id == asset.id,
            AssetLink.target_type == target_type,
            AssetLink.target_id == target_id,
        )
    )
    if not link:
        return  # the approval makes the link: with none there is nothing to learn from
    await record_user_feedback(db, asset=asset, target_type=target_type, target_id=target_id)
