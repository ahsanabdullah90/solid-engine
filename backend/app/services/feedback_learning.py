from __future__ import annotations

import fnmatch
import math
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetLink, AssetStatus, LinkTargetType, Project
from app.db.models_rules import SmartRule
from app.services.executor import MoveConflictPolicy, _unique_destination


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

    stmt = (
        select(Asset.embedding, AssetLink.verified_by_user)
        .join(AssetLink, AssetLink.asset_id == Asset.id)
        .where(
            AssetLink.target_type == LinkTargetType.PROJECT,
            AssetLink.target_id == project_id,
            Asset.embedding.is_not(None),
        )
    )
    rows = (await db.execute(stmt)).all()
    weighted = [(list(emb), 2.0 if verified else 1.0) for emb, verified in rows if emb is not None]
    centroid = compute_weighted_centroid(weighted)
    if centroid is None:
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
        if rule_matches_file(
            path_prefix=rule.path_prefix,
            filename_glob=rule.filename_glob,
            ext=rule.ext,
            keyword_any=rule.keyword_any or [],
            full_path=full_path,
            filename=filename,
            file_ext=ext,
            preview=preview,
        ):
            return rule
    return None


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
        rules = [single] if single else []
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
        .where(Asset.status.notin_({AssetStatus.MISSING, AssetStatus.QUARANTINED}))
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


async def learn_rule_from_feedback(
    db: AsyncSession,
    *,
    asset: Asset,
    target_type: LinkTargetType,
    target_id: uuid.UUID,
    min_examples: int = 2,
) -> SmartRule | None:
    """Auto-create a folder+extension SmartRule once >= min_examples verified links share a pattern."""
    parent_folder = str(Path(asset.full_path).parent)
    existing = await db.scalar(
        select(SmartRule).where(
            SmartRule.path_prefix == parent_folder,
            SmartRule.ext == asset.ext,
            SmartRule.target_type == target_type,
            SmartRule.target_id == target_id,
        )
    )
    if existing:
        return None

    # Count verified assets in the same parent folder + extension linked to the same target
    same_pattern_count = int(
        await db.scalar(
            select(func.count(AssetLink.id))
            .join(Asset, Asset.id == AssetLink.asset_id)
            .where(
                AssetLink.target_type == target_type,
                AssetLink.target_id == target_id,
                AssetLink.verified_by_user.is_(True),
                Asset.ext == asset.ext,
                Asset.full_path.like(f"{parent_folder}%"),
            )
        )
        or 0
    )
    if same_pattern_count < min_examples:
        return None

    rule = SmartRule(
        name=f"Auto: {Path(parent_folder).name}/*{asset.ext or ''}",
        priority=80,
        enabled=True,
        path_prefix=parent_folder,
        ext=asset.ext or None,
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
