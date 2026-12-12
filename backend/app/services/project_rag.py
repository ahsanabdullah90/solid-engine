from __future__ import annotations

import uuid
from typing import Any

import httpx
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    Category,
    LinkTargetType,
    WatchedRoot,
)
from app.graph.nodes import detect_sensitivity
from app.services.cost_guard import can_spend_cloud, record_usage
from app.workers.gpu_service import gpu_manager

RAG_SYSTEM_PROMPT = (
    "You are Solid Engine's private knowledge assistant. Answer the user's question using ONLY "
    "the numbered local file excerpts provided below. Cite supporting files inline as [1], [2], etc. "
    "If the excerpts do not contain the answer, say so clearly without inventing facts."
)


def build_rag_context(assets: list[Asset]) -> tuple[str, list[dict[str, Any]]]:
    """Format retrieved assets into numbered context blocks and structured citation metadata."""
    blocks: list[str] = []
    citations: list[dict[str, Any]] = []
    for idx, asset in enumerate(assets, start=1):
        snippet = (asset.extracted_text_preview or asset.summary or "").strip()[:1800]
        blocks.append(f"[{idx}] {asset.filename} ({asset.full_path})\n{snippet}")
        citations.append(
            {
                "index": idx,
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "full_path": asset.full_path,
                "snippet": snippet[:220],
            }
        )
    return "\n\n".join(blocks), citations


def build_chunk_rag_context(
    chunk_rows: list[tuple[AssetChunk, Asset]],
) -> tuple[str, list[dict[str, Any]]]:
    """Format page- and heading-anchored chunks into numbered RAG context blocks and citations."""
    blocks: list[str] = []
    citations: list[dict[str, Any]] = []
    for idx, (chunk, asset) in enumerate(chunk_rows, start=1):
        anchors: list[str] = []
        if chunk.page_number is not None:
            anchors.append(f"p.{chunk.page_number}")
        if chunk.heading:
            anchors.append(f"§ {chunk.heading}")
        anchor_str = f" ({' · '.join(anchors)})" if anchors else ""
        snippet = chunk.content.strip()[:1800]
        blocks.append(f"[{idx}] {asset.filename}{anchor_str} [{asset.full_path}]\n{snippet}")
        citations.append(
            {
                "index": idx,
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "full_path": asset.full_path,
                "snippet": snippet[:220],
                "page_number": chunk.page_number,
                "heading": chunk.heading,
                "chunk_index": chunk.chunk_index,
            }
        )
    return "\n\n".join(blocks), citations


def decide_rag_provider(
    *,
    requested_provider: str,
    is_sensitive: bool,
    cloud_budget_ok: bool,
    has_deepseek: bool,
    has_claude: bool,
) -> str:
    """Enforce strict privacy routing: sensitive scopes always stay 100% on local RTX 3070 Ti."""
    if is_sensitive or requested_provider == "local" or not cloud_budget_ok:
        return "local"
    if requested_provider == "claude" and has_claude:
        return "claude"
    if requested_provider == "deepseek" and has_deepseek:
        return "deepseek"
    if has_deepseek:
        return "deepseek"
    if has_claude:
        return "claude"
    return "local"


async def _retrieve_scoped_assets(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None,
    scope_id: uuid.UUID | None,
    top_k: int,
) -> tuple[list[Asset], bool]:
    """Retrieve top-K assets inside the requested Project/Category scope and evaluate sensitivity."""
    is_sensitive = False
    stmt = select(Asset).where(Asset.status.notin_({AssetStatus.QUARANTINED, AssetStatus.MISSING}))

    if scope_type in ("PROJECT", "CATEGORY") and scope_id is not None:
        stmt = stmt.join(AssetLink, AssetLink.asset_id == Asset.id).where(
            AssetLink.target_type == LinkTargetType(scope_type),
            AssetLink.target_id == scope_id,
        )
        if scope_type == "CATEGORY":
            cat = await db.get(Category, scope_id)
            if cat and cat.is_sensitive:
                is_sensitive = True

    query_vec: list[float] | None = None
    try:
        vecs = await gpu_manager.embed_texts([question], priority="interactive")
        if vecs:
            query_vec = vecs[0]
    except Exception:
        query_vec = None

    if query_vec is not None:
        vec_stmt = (
            stmt.where(Asset.embedding.is_not(None))
            .order_by(Asset.embedding.cosine_distance(query_vec).asc())
            .limit(top_k)
        )
        assets = list((await db.scalars(vec_stmt)).all())
    else:
        like = f"%{question.strip()[:80]}%"
        kw_stmt = stmt.where(
            Asset.filename.ilike(like) | Asset.extracted_text_preview.ilike(like)
        ).limit(top_k)
        assets = list((await db.scalars(kw_stmt)).all())

    # Check if any retrieved asset is in a local_only root or contains PII patterns
    root_cache: dict[uuid.UUID, bool] = {}
    for asset in assets:
        if asset.root_id not in root_cache:
            root = await db.get(WatchedRoot, asset.root_id)
            root_cache[asset.root_id] = bool(root.local_only) if root else False
        if detect_sensitivity(
            asset.full_path,
            asset.filename,
            asset.extracted_text_preview or "",
            root_cache[asset.root_id],
        ):
            is_sensitive = True
            break

    return assets, is_sensitive


async def _retrieve_scoped_chunks(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None,
    scope_id: uuid.UUID | None,
    top_k: int,
) -> tuple[list[tuple[AssetChunk, Asset]], bool]:
    """Retrieve top-K page/heading-anchored AssetChunks inside the requested scope."""
    is_sensitive = False
    stmt = (
        select(AssetChunk, Asset)
        .join(Asset, Asset.id == AssetChunk.asset_id)
        .where(Asset.status.notin_({AssetStatus.QUARANTINED, AssetStatus.MISSING}))
    )

    if scope_type in ("PROJECT", "CATEGORY") and scope_id is not None:
        stmt = stmt.join(AssetLink, AssetLink.asset_id == Asset.id).where(
            AssetLink.target_type == LinkTargetType(scope_type),
            AssetLink.target_id == scope_id,
        )
        if scope_type == "CATEGORY":
            cat = await db.get(Category, scope_id)
            if cat and cat.is_sensitive:
                is_sensitive = True

    query_vec: list[float] | None = None
    try:
        vecs = await gpu_manager.embed_texts([question], priority="interactive")
        if vecs:
            query_vec = vecs[0]
    except Exception:
        query_vec = None

    if query_vec is not None:
        vec_stmt = (
            stmt.where(AssetChunk.embedding.is_not(None))
            .order_by(AssetChunk.embedding.cosine_distance(query_vec).asc())
            .limit(top_k)
        )
        rows = list((await db.execute(vec_stmt)).all())
    else:
        like = f"%{question.strip()[:80]}%"
        kw_stmt = stmt.where(AssetChunk.content.ilike(like) | AssetChunk.heading.ilike(like)).limit(
            top_k
        )
        rows = list((await db.execute(kw_stmt)).all())

    chunk_rows = [(chunk, asset) for chunk, asset in rows]
    root_cache: dict[uuid.UUID, bool] = {}
    for _chunk, asset in chunk_rows:
        if asset.root_id not in root_cache:
            root = await db.get(WatchedRoot, asset.root_id)
            root_cache[asset.root_id] = bool(root.local_only) if root else False
        if detect_sensitivity(
            asset.full_path,
            asset.filename,
            asset.extracted_text_preview or "",
            root_cache[asset.root_id],
        ):
            is_sensitive = True
            break

    return chunk_rows, is_sensitive


async def _ask_ollama(question: str, context: str) -> tuple[str, str]:
    model_name = settings.local_vlm_model
    payload = {
        "model": model_name,
        "stream": False,
        "keep_alive": settings.local_vlm_keep_alive,
        "options": {"temperature": 0.1, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": RAG_SYSTEM_PROMPT},
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
        ],
    }
    async with gpu_manager._heavy_lock:
        gpu_manager._unload_heavy_models()
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(
                f"{settings.ollama_base_url.rstrip('/')}/api/chat", json=payload
            )
            resp.raise_for_status()
            data = resp.json()
            return (data.get("message") or {}).get("content", ""), f"local:{model_name}"


async def answer_scoped_question(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None = None,
    scope_id: uuid.UUID | None = None,
    provider: str = "auto",
    top_k: int = 6,
) -> dict[str, Any]:
    """Run privacy-aware RAG over a specific Project, Personal Category, or all tracked files."""
    chunk_rows, is_sensitive = await _retrieve_scoped_chunks(
        db, question=question, scope_type=scope_type, scope_id=scope_id, top_k=top_k
    )
    if chunk_rows:
        context, citations = build_chunk_rag_context(chunk_rows)
    else:
        assets, is_sensitive = await _retrieve_scoped_assets(
            db, question=question, scope_type=scope_type, scope_id=scope_id, top_k=top_k
        )
        if not assets:
            return {
                "answer": "No matching indexed files were found in this scope yet.",
                "model_used": "none",
                "is_private_local": True,
                "citations": [],
            }
        context, citations = build_rag_context(assets)
    budget_ok = await can_spend_cloud(db)
    chosen = decide_rag_provider(
        requested_provider=provider,
        is_sensitive=is_sensitive,
        cloud_budget_ok=budget_ok,
        has_deepseek=bool(settings.deepseek_api_key),
        has_claude=bool(settings.anthropic_api_key),
    )

    if chosen == "local":
        try:
            answer, model_used = await _ask_ollama(question, context)
        except Exception as exc:
            answer = f"Local GPU chat model (Ollama) is unavailable ({exc}). Showing top matching files below."
            model_used = "local:unavailable"
        return {
            "answer": answer,
            "model_used": model_used,
            "is_private_local": True,
            "citations": citations,
        }

    if chosen == "claude":
        client = AsyncAnthropic(api_key=settings.anthropic_api_key)
        resp = await client.messages.create(
            model=settings.claude_model,
            max_tokens=900,
            temperature=0.1,
            system=RAG_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"}],
        )
        answer = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        await record_usage(
            db,
            provider="claude",
            model=settings.claude_model,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
        )
        return {
            "answer": answer,
            "model_used": settings.claude_model,
            "is_private_local": False,
            "citations": citations,
        }

    # Default cloud tier: DeepSeek
    client = AsyncOpenAI(api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url)
    resp = await client.chat.completions.create(
        model=settings.deepseek_model,
        temperature=0.1,
        messages=[
            {"role": "system", "content": RAG_SYSTEM_PROMPT},
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
        ],
    )
    answer = resp.choices[0].message.content or ""
    in_tok = resp.usage.prompt_tokens if resp.usage else 0
    out_tok = resp.usage.completion_tokens if resp.usage else 0
    await record_usage(
        db,
        provider="deepseek",
        model=settings.deepseek_model,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )
    return {
        "answer": answer,
        "model_used": settings.deepseek_model,
        "is_private_local": False,
        "citations": citations,
    }
