from __future__ import annotations

import uuid

from sqlalchemy import or_, select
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
from app.services.embeddings import NEAR_DUPLICATE_SIMILARITY
from app.services.text_search import (
    compute_text_shingles,
    extract_search_tokens,
    score_text_match,
)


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
    cpu_similarity_threshold: float = 0.78,
    limit: int = 5,
) -> DuplicateGroup | None:
    """Find semantically near-duplicate documents via pgvector or CPU shingle Jaccard."""
    if asset.status not in ACTIVE_DEDUP_STATUSES:
        return None

    if asset.embedding is None or not asset.embedding_model:
        if not asset.extracted_text_preview:
            return None
        anchor_shingles = compute_text_shingles(asset.extracted_text_preview)
        if not anchor_shingles:
            return None

        cand_rows = (
            await db.execute(
                select(Asset.id, Asset.sha256, Asset.extracted_text_preview)
                .where(
                    Asset.id != asset.id,
                    Asset.extracted_text_preview.is_not(None),
                    Asset.status.in_(ACTIVE_DEDUP_STATUSES),
                )
                .order_by(Asset.updated_at.desc())
                .limit(500)
            )
        ).all()

        matched: list[tuple[uuid.UUID, float]] = []
        for cand_id, cand_sha, cand_preview in cand_rows:
            if asset.sha256 and cand_sha and asset.sha256 == cand_sha:
                continue
            cand_shingles = compute_text_shingles(cand_preview or "")
            if not cand_shingles:
                continue
            sim = len(anchor_shingles & cand_shingles) / len(anchor_shingles | cand_shingles)
            if sim >= cpu_similarity_threshold:
                matched.append((cand_id, round(sim, 4)))

        if not matched:
            return None

        matched.sort(key=lambda pair: pair[1], reverse=True)
        top_matched = matched[:limit]
        sim_by_id = dict(top_matched)
        hydrated = list(
            (await db.scalars(select(Asset).where(Asset.id.in_(list(sim_by_id.keys()))))).all()
        )
        near_matches = [(cand, sim_by_id[cand.id]) for cand in hydrated if cand.id in sim_by_id]
        if not near_matches:
            return None
        return await _upsert_near_group(
            db,
            anchor=asset,
            matches=near_matches,
            match_type=DuplicateMatchType.NEAR_TEXT,
        )

    # Each model scores similarity differently; compare only vectors of the same model.
    threshold = NEAR_DUPLICATE_SIMILARITY.get(asset.embedding_model, similarity_threshold)
    max_distance = 1.0 - max(threshold, similarity_threshold)
    distance_expr = Asset.embedding.cosine_distance(asset.embedding)

    stmt = (
        select(Asset, distance_expr.label("dist"))
        .where(
            Asset.id != asset.id,
            Asset.embedding.is_not(None),
            Asset.embedding_model == asset.embedding_model,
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
    embedding_model: str | None = None,
    limit: int = 20,
) -> list[tuple[Asset, float]]:
    """Hybrid semantic (pgvector) + keyword (filename/preview) search merged via RRF.

    Only vectors made by ``embedding_model`` (the query's model) are compared.
    """
    ranked_lists: list[list[uuid.UUID]] = []

    if query_embedding is not None and embedding_model:
        vec_stmt = (
            select(Asset.id)
            .where(
                Asset.embedding.is_not(None),
                Asset.embedding_model == embedding_model,
                Asset.status != AssetStatus.QUARANTINED,
            )
            .order_by(Asset.embedding.cosine_distance(query_embedding).asc())
            .limit(limit * 2)
        )
        ranked_lists.append(list((await db.scalars(vec_stmt)).all()))

    if query.strip():
        tokens = extract_search_tokens(query)
        if tokens:
            clauses = [
                Asset.filename.ilike(f"%{t}%") | Asset.extracted_text_preview.ilike(f"%{t}%")
                for t in tokens
            ]
            kw_rows = (
                await db.execute(
                    select(Asset.id, Asset.filename, Asset.extracted_text_preview)
                    .where(Asset.status != AssetStatus.QUARANTINED, or_(*clauses))
                    .order_by(Asset.updated_at.desc())
                    .limit(max(limit * 5, 60))
                )
            ).all()
            scored = [
                (aid, score_text_match(query, filename=fn or "", content=preview or ""))
                for aid, fn, preview in kw_rows
            ]
            scored = [(aid, sc) for aid, sc in scored if sc > 0.0]
            scored.sort(key=lambda pair: pair[1], reverse=True)
            if scored:
                ranked_lists.append([aid for aid, _ in scored[: limit * 2]])

    fused = reciprocal_rank_fusion(ranked_lists)[:limit]
    if not fused:
        return []

    id_list = [item_id for item_id, _ in fused]
    assets_by_id = {
        a.id: a for a in (await db.scalars(select(Asset).where(Asset.id.in_(id_list)))).all()
    }
    return [(assets_by_id[aid], round(score, 5)) for aid, score in fused if aid in assets_by_id]
