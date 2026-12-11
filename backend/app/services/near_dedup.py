from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import (
    Asset,
    AssetStatus,
    DuplicateGroup,
    DuplicateGroupStatus,
    DuplicateMatchType,
    DuplicateMember,
)
from app.services.dedup import ACTIVE_DEDUP_STATUSES, score_canonical_asset


def phash_hamming_distance(hex_a: str, hex_b: str) -> int:
    """Compute Hamming distance between two hex-encoded perceptual hashes."""
    try:
        return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()
    except ValueError:
        return 64


def reciprocal_rank_fusion(
    ranked_lists: list[list[uuid.UUID]],
    *,
    k: int = 60,
) -> list[tuple[uuid.UUID, float]]:
    """Combine semantic and keyword rankings via Reciprocal Rank Fusion (RRF)."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in ranked_lists:
        for rank, item_id in enumerate(ranking, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)


async def detect_near_text_duplicates(
    db: AsyncSession,
    asset: Asset,
    *,
    similarity_threshold: float = 0.94,
    limit: int = 5,
) -> DuplicateGroup | None:
    """Find semantically near-duplicate documents via pgvector cosine distance."""
    if asset.embedding is None or asset.status not in ACTIVE_DEDUP_STATUSES:
        return None

    max_distance = 1.0 - similarity_threshold
    distance_expr = Asset.embedding.cosine_distance(asset.embedding)

    stmt = (
        select(Asset, distance_expr.label("dist"))
        .where(
            Asset.id != asset.id,
            Asset.embedding.is_not(None),
            Asset.status.in_(ACTIVE_DEDUP_STATUSES),
            distance_expr <= max_distance,
        )
        .order_by(distance_expr.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    near_matches = [
        (cand, round(1.0 - float(dist), 4))
        for cand, dist in rows
        if not (asset.sha256 and cand.sha256 and asset.sha256 == cand.sha256)
    ]
    if not near_matches:
        return None

    return await _upsert_near_group(
        db,
        anchor=asset,
        matches=near_matches,
        match_type=DuplicateMatchType.NEAR_TEXT,
    )


async def detect_near_image_duplicates(
    db: AsyncSession,
    asset: Asset,
    *,
    max_hamming: int = 4,
) -> DuplicateGroup | None:
    """Find resized, compressed, or re-saved near-duplicate images via 64-bit pHash."""
    if not asset.perceptual_hash or asset.status not in ACTIVE_DEDUP_STATUSES:
        return None

    rows = (
        await db.execute(
            select(Asset.id, Asset.perceptual_hash, Asset.sha256).where(
                Asset.id != asset.id,
                Asset.perceptual_hash.is_not(None),
                Asset.status.in_(ACTIVE_DEDUP_STATUSES),
            )
        )
    ).all()
    matched_sims: dict[uuid.UUID, float] = {}
    for cand_id, cand_phash, cand_sha in rows:
        if asset.sha256 and cand_sha and asset.sha256 == cand_sha:
            continue
        dist = phash_hamming_distance(asset.perceptual_hash, cand_phash or "")
        if dist <= max_hamming:
            matched_sims[cand_id] = round(1.0 - (dist / 64.0), 4)

    if not matched_sims:
        return None

    hydrated = list(
        (await db.scalars(select(Asset).where(Asset.id.in_(list(matched_sims.keys()))))).all()
    )
    near_matches = [(cand, matched_sims[cand.id]) for cand in hydrated if cand.id in matched_sims]
    if not near_matches:
        return None

    return await _upsert_near_group(
        db,
        anchor=asset,
        matches=near_matches,
        match_type=DuplicateMatchType.NEAR_IMAGE,
    )


async def _upsert_near_group(
    db: AsyncSession,
    *,
    anchor: Asset,
    matches: list[tuple[Asset, float]],
    match_type: DuplicateMatchType,
) -> DuplicateGroup:
    all_assets = [anchor] + [m[0] for m in matches]
    best_sim = max(m[1] for m in matches)
    member_ids = [a.id for a in all_assets]

    existing_group = await db.scalar(
        select(DuplicateGroup)
        .join(DuplicateMember)
        .where(
            DuplicateGroup.match_type == match_type,
            DuplicateGroup.status == DuplicateGroupStatus.OPEN,
            DuplicateMember.asset_id.in_(member_ids),
        )
        .options(selectinload(DuplicateGroup.members))
    )

    if existing_group is None:
        existing_group = DuplicateGroup(
            match_type=match_type,
            similarity_score=best_sim,
            status=DuplicateGroupStatus.OPEN,
        )
        db.add(existing_group)
        await db.flush()
        existing_ids: set[uuid.UUID] = set()
    else:
        existing_ids = {m.asset_id for m in existing_group.members}
        existing_group.similarity_score = max(existing_group.similarity_score, best_sim)

    best_id: uuid.UUID | None = None
    best_score = -1e9
    for item in all_assets:
        score = score_canonical_asset(item)
        # For near-duplicate images, favor higher resolution / larger file size
        if match_type == DuplicateMatchType.NEAR_IMAGE:
            score += min(item.size_bytes / (1024 * 1024), 15.0)
        if score > best_score:
            best_score = score
            best_id = item.id
        if item.id not in existing_ids:
            db.add(
                DuplicateMember(
                    group_id=existing_group.id,
                    asset_id=item.id,
                    canonical_score=round(score, 2),
                )
            )

    existing_group.canonical_asset_id = best_id
    await db.commit()
    await db.refresh(existing_group)
    return existing_group


async def hybrid_search_assets(
    db: AsyncSession,
    *,
    query: str,
    query_embedding: list[float] | None,
    limit: int = 20,
) -> list[tuple[Asset, float]]:
    """Hybrid semantic (pgvector) + keyword (filename/preview) search merged via RRF."""
    ranked_lists: list[list[uuid.UUID]] = []

    if query_embedding is not None:
        vec_stmt = (
            select(Asset.id)
            .where(Asset.embedding.is_not(None), Asset.status != AssetStatus.QUARANTINED)
            .order_by(Asset.embedding.cosine_distance(query_embedding).asc())
            .limit(limit * 2)
        )
        ranked_lists.append(list((await db.scalars(vec_stmt)).all()))

    if query.strip():
        like = f"%{query.strip()}%"
        kw_stmt = (
            select(Asset.id)
            .where(
                Asset.status != AssetStatus.QUARANTINED,
                Asset.filename.ilike(like) | Asset.extracted_text_preview.ilike(like),
            )
            .order_by(Asset.updated_at.desc())
            .limit(limit * 2)
        )
        ranked_lists.append(list((await db.scalars(kw_stmt)).all()))

    fused = reciprocal_rank_fusion(ranked_lists)[:limit]
    if not fused:
        return []

    id_list = [item_id for item_id, _ in fused]
    assets_by_id = {
        a.id: a
        for a in (await db.scalars(select(Asset).where(Asset.id.in_(id_list)))).all()
    }
    return [(assets_by_id[aid], round(score, 5)) for aid, score in fused if aid in assets_by_id]
