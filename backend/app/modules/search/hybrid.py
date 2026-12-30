"""Search by meaning and keywords together, merged with Reciprocal Rank Fusion."""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus
from app.services.text_search import (
    extract_search_tokens,
    reciprocal_rank_fusion,
    score_text_match,
)

# Sealed and purged files are ARCHIVED: nothing of them may be found.
NOT_SEARCHED = (AssetStatus.QUARANTINED, AssetStatus.ARCHIVED)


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
                Asset.status.notin_(NOT_SEARCHED),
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
                    .where(Asset.status.notin_(NOT_SEARCHED), or_(*clauses))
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
