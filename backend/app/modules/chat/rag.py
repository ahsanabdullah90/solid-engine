"""Project chat: answers questions from the user's own files at the best level the computer allows.

Levels (see ``decide_rag_levels``): local AI and/or cloud AI (normal files only), and always, as the
last resort, the best-matching passages with no AI. Private files never go to the cloud.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from typing import Any

import httpx
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.config import CLAUDE_BASE_URL, settings
from app.db.models import (
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    Category,
    LinkTargetType,
    WatchedRoot,
)
from app.modules.chat import cache as chat_cache
from app.services import workload
from app.services.cost_guard import (
    can_spend_cloud,
    estimate_call_usd,
    reserve_cloud_call,
    settle_cloud_call,
)
from app.services.embeddings import embed
from app.services.incidents import circuit_breakers
from app.services.llm_clients import DEEPSEEK_NO_THINKING, LLM_REQUEST_TIMEOUT_SECONDS
from app.services.local_ai import current_model, local_ai_ready, supports_images
from app.services.privacy import cloud_filename, detect_sensitivity
from app.services.text_search import (
    extract_search_tokens,
    reciprocal_rank_fusion,
    score_text_match,
)
from app.workers.gpu_service import gpu_manager

logger = logging.getLogger("solid_engine.project_rag")

RAG_SYSTEM_PROMPT = (
    "You are Solid Engine's private knowledge assistant. Answer the user's question using ONLY "
    "the numbered local file excerpts provided below. Cite supporting files inline as [1], [2], etc. "
    "If the excerpts do not contain the answer, say so clearly without inventing facts."
)

PASSAGES_LEAD = "No AI is available for this question, so here are the passages that match best:"
NO_MATCH_ANSWER = "No matching indexed files were found in this scope yet."
CHUNK_CHARS = 1800  # most text taken from one passage
CITATION_SNIPPET_CHARS = 300
LOCAL_TIMEOUT_SECONDS = 120.0
LOCAL_LOCK_WAIT_SECONDS = 20.0
LOCAL_TEXT_KEEP_ALIVE = "5m"
LEVEL_LABELS = {"local_ai": "local AI", "claude": "Claude", "deepseek": "DeepSeek"}
OVER_LIMIT = "cloud AI is over today's spending limit"


class _Skip(Exception):
    """A level could not answer; ``reason`` is a short lowercase fragment for the user note."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --------------------------------------------------------------------------- context building
def build_rag_context(assets: list[Asset]) -> tuple[str, list[dict[str, Any]]]:
    """Format retrieved assets into numbered context blocks and structured citation metadata."""
    blocks: list[str] = []
    citations: list[dict[str, Any]] = []
    for idx, asset in enumerate(assets, start=1):
        snippet = (asset.extracted_text_preview or asset.summary or "").strip()[:CHUNK_CHARS]
        # The prompt may go to the cloud, so it names the file but never its folder.
        blocks.append(f"[{idx}] {cloud_filename(asset.filename)}\n{snippet}")
        citations.append(
            {
                "index": idx,
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "full_path": asset.full_path,
                "snippet": snippet[:CITATION_SNIPPET_CHARS],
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
        snippet = chunk.content.strip()[:CHUNK_CHARS]
        blocks.append(f"[{idx}] {cloud_filename(asset.filename)}{anchor_str}\n{snippet}")
        citations.append(
            {
                "index": idx,
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "full_path": asset.full_path,
                "snippet": snippet[:CITATION_SNIPPET_CHARS],
                "page_number": chunk.page_number,
                "heading": chunk.heading,
                "chunk_index": chunk.chunk_index,
            }
        )
    return "\n\n".join(blocks), citations


def _chunk_size(row: tuple[AssetChunk, Asset]) -> int:
    return min(len(row[0].content.strip()), CHUNK_CHARS) + len(row[1].filename) + 40


def _asset_size(asset: Asset) -> int:
    text = (asset.extracted_text_preview or asset.summary or "").strip()
    return min(len(text), CHUNK_CHARS) + len(asset.filename) + 20


def trim_to_budget(items: list[Any], size_of: Any, max_chars: int) -> list[Any]:
    """Keep the best-ranked items (the list is ranked) while the total stays within max_chars.

    The first item always stays so there is something to answer from.
    """
    kept: list[Any] = []
    total = 0
    for item in items:
        size = int(size_of(item))
        if kept and total + size > max_chars:
            break
        kept.append(item)
        total += size
    return kept


def build_passages_answer(citations: list[dict[str, Any]]) -> str:
    """The no-AI answer: the best-matching passages with file name, page/heading and a snippet."""
    lines = [PASSAGES_LEAD, ""]
    for cit in citations:
        anchors: list[str] = []
        if cit.get("page_number") is not None:
            anchors.append(f"p.{cit['page_number']}")
        if cit.get("heading"):
            anchors.append(f"§ {cit['heading']}")
        anchor_str = f" ({' · '.join(anchors)})" if anchors else ""
        snippet = " ".join(str(cit.get("snippet") or "").split())[:CITATION_SNIPPET_CHARS]
        lines.append(f"[{cit['index']}] {cit['filename']}{anchor_str}: {snippet}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- privacy
async def _category_is_private(db: AsyncSession, category_id: uuid.UUID) -> bool:
    """A category is private when it, or its parent, is marked sensitive."""
    category = await db.get(Category, category_id)
    if category is None:
        return False
    if category.is_sensitive:
        return True
    parent = await db.get(Category, category.parent_id) if category.parent_id else None
    return bool(parent and parent.is_sensitive)


def context_is_private(
    items: list[tuple[str, Asset]],
    *,
    scope_sensitive: bool,
    local_only_roots: set[uuid.UUID],
    sensitive_asset_ids: set[uuid.UUID],
) -> bool:
    """True if any passage must stay on this computer (checked per file, before the prompt exists).

    A passage is private when its folder is local-only, its path/name/preview or the passage text
    itself matches the sensitive patterns, or the file is linked to a sensitive category.
    """
    if scope_sensitive:
        return True
    for text, asset in items:
        if asset.root_id in local_only_roots or asset.id in sensitive_asset_ids:
            return True
        preview = asset.extracted_text_preview or ""
        if detect_sensitivity(asset.full_path, asset.filename, preview, False):
            return True
        if text and detect_sensitivity("", "", text, False):
            return True
    return False


async def _load_privacy_facts(
    db: AsyncSession, assets: list[Asset]
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """(ids of local-only folders, ids of files linked to a sensitive category) for these files."""
    if not assets:
        return set(), set()
    root_ids = {a.root_id for a in assets}
    asset_ids = {a.id for a in assets}
    local_roots = set(
        (
            await db.scalars(
                select(WatchedRoot.id).where(
                    WatchedRoot.id.in_(root_ids), WatchedRoot.local_only.is_(True)
                )
            )
        ).all()
    )
    parent = aliased(Category)
    sensitive = set(
        (
            await db.scalars(
                select(AssetLink.asset_id)
                .join(Category, Category.id == AssetLink.target_id)
                .outerjoin(parent, parent.id == Category.parent_id)
                .where(
                    AssetLink.asset_id.in_(asset_ids),
                    AssetLink.target_type == LinkTargetType.CATEGORY,
                    or_(Category.is_sensitive.is_(True), parent.is_sensitive.is_(True)),
                )
            )
        ).all()
    )
    return local_roots, sensitive


# --------------------------------------------------------------------------- level order
def decide_rag_levels(
    *,
    requested_provider: str,
    is_private: bool,
    strong_local: bool,
    has_claude: bool,
    has_deepseek: bool,
) -> list[str]:
    """Order of AI levels to try (the passages answer always follows).

    Private context or "This computer only": local AI. Otherwise a capable GPU tries local AI
    first (free), a laptop tries cloud first (Claude Haiku is cheaper than DeepSeek) and keeps
    the slow small local model as the backup. Old "claude"/"deepseek" requests only change which
    cloud goes first, and never apply to private context.
    """
    if is_private or requested_provider == "local":
        return ["local_ai"]
    cloud: list[str] = []
    if has_claude:
        cloud.append("claude")
    if has_deepseek:
        cloud.append("deepseek")
    if requested_provider in cloud:
        cloud.remove(requested_provider)
        cloud.insert(0, requested_provider)
    return ["local_ai", *cloud] if strong_local else [*cloud, "local_ai"]


# --------------------------------------------------------------------------- retrieval
def _fuse(vector_rows: list[Any], keyword_rows: list[Any], id_of: Any, top_k: int) -> list[Any]:
    """Merge the meaning-search and word-search rankings with reciprocal rank fusion."""
    by_id: dict[uuid.UUID, Any] = {}
    for row in [*vector_rows, *keyword_rows]:
        by_id.setdefault(id_of(row), row)
    ranked = reciprocal_rank_fusion(
        [[id_of(r) for r in vector_rows], [id_of(r) for r in keyword_rows]]
    )
    return [by_id[item_id] for item_id, _score in ranked[:top_k]]


async def _retrieve_scoped_assets(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None,
    scope_id: uuid.UUID | None,
    top_k: int,
) -> tuple[list[Asset], bool]:
    """Top-K assets inside the scope (meaning + words fused) and whether the scope is sensitive."""
    scope_sensitive = False
    stmt = select(Asset).where(Asset.status.notin_({AssetStatus.QUARANTINED, AssetStatus.MISSING}))

    scoped = scope_type in ("PROJECT", "CATEGORY") and scope_id is not None
    if scoped:
        stmt = stmt.join(AssetLink, AssetLink.asset_id == Asset.id).where(
            AssetLink.target_type == LinkTargetType(scope_type),
            AssetLink.target_id == scope_id,
        )
        if scope_type == "CATEGORY":
            scope_sensitive = await _category_is_private(db, scope_id)

    model, vecs = await embed([question], query=True, priority="interactive")
    query_vec = vecs[0] if vecs else None

    vector_rows: list[Asset] = []
    if query_vec is not None:
        vec_stmt = (
            stmt.where(Asset.embedding.is_not(None), Asset.embedding_model == model)
            .order_by(Asset.embedding.cosine_distance(query_vec).asc())
            .limit(top_k * 2)
        )
        vector_rows = list((await db.scalars(vec_stmt)).all())

    keyword_rows: list[Asset] = []
    tokens = extract_search_tokens(question)
    if tokens:
        clauses = [
            Asset.filename.ilike(f"%{t}%") | Asset.extracted_text_preview.ilike(f"%{t}%")
            for t in tokens
        ]
        kw_stmt = (
            stmt.where(or_(*clauses)).order_by(Asset.updated_at.desc()).limit(max(top_k * 6, 40))
        )
        candidates = list((await db.scalars(kw_stmt)).all())
        scored = [
            (
                a,
                score_text_match(
                    question, filename=a.filename, content=a.extracted_text_preview or ""
                ),
            )
            for a in candidates
        ]
        scored = [(a, sc) for a, sc in scored if sc > 0.0]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        keyword_rows = [a for a, _ in scored[: top_k * 2]]

    assets = _fuse(vector_rows, keyword_rows, lambda a: a.id, top_k)
    if not assets and scoped:
        assets = list((await db.scalars(stmt.order_by(Asset.updated_at.desc()).limit(top_k))).all())
    return assets, scope_sensitive


async def _retrieve_scoped_chunks(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None,
    scope_id: uuid.UUID | None,
    top_k: int,
) -> tuple[list[tuple[AssetChunk, Asset]], bool]:
    """Top-K page/heading-anchored chunks inside the scope (meaning + words fused)."""
    scope_sensitive = False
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
            scope_sensitive = await _category_is_private(db, scope_id)

    model, vecs = await embed([question], query=True, priority="interactive")
    query_vec = vecs[0] if vecs else None

    vector_rows: list[tuple[AssetChunk, Asset]] = []
    if query_vec is not None:
        vec_stmt = (
            stmt.where(AssetChunk.embedding.is_not(None), AssetChunk.embedding_model == model)
            .order_by(AssetChunk.embedding.cosine_distance(query_vec).asc())
            .limit(top_k * 2)
        )
        vector_rows = [(c, a) for c, a in (await db.execute(vec_stmt)).all()]

    keyword_rows: list[tuple[AssetChunk, Asset]] = []
    tokens = extract_search_tokens(question)
    if tokens:
        clauses = [
            AssetChunk.content.ilike(f"%{t}%")
            | AssetChunk.heading.ilike(f"%{t}%")
            | Asset.filename.ilike(f"%{t}%")
            for t in tokens
        ]
        kw_stmt = stmt.where(or_(*clauses)).limit(max(top_k * 8, 50))
        candidates = [(c, a) for c, a in (await db.execute(kw_stmt)).all()]
        scored = [
            (
                (chunk, asset),
                score_text_match(
                    question,
                    filename=asset.filename,
                    heading=chunk.heading or "",
                    content=chunk.content,
                ),
            )
            for chunk, asset in candidates
        ]
        scored = [(pair, sc) for pair, sc in scored if sc > 0.0]
        scored.sort(key=lambda item: item[1], reverse=True)
        keyword_rows = [pair for pair, _ in scored[: top_k * 2]]

    rows = _fuse(vector_rows, keyword_rows, lambda pair: pair[0].id, top_k)
    return rows, scope_sensitive


# --------------------------------------------------------------------------- the levels
def _user_prompt(question: str, context: str) -> str:
    return f"Context:\n{context}\n\nQuestion: {question}"


async def _reserve(db: AsyncSession, provider: str, model: str, prompt: str) -> uuid.UUID:
    """Reserve the answer's estimated cost before it is sent, or skip this level."""
    reservation = await reserve_cloud_call(
        db,
        provider=provider,
        model=model,
        estimated_usd=estimate_call_usd(
            provider,
            model,
            len(RAG_SYSTEM_PROMPT) + len(prompt),
            settings.chat_max_answer_tokens,
        ),
    )
    if reservation is None:
        raise _Skip(OVER_LIMIT)
    return reservation


async def _settle(
    db: AsyncSession,
    reservation: uuid.UUID,
    provider: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    *,
    failed: bool = False,
) -> None:
    await settle_cloud_call(
        db,
        reservation,
        provider=provider,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        failed=failed,
    )


async def _ask_claude(db: AsyncSession, question: str, context: str) -> tuple[str, str]:
    client = AsyncAnthropic(
        api_key=settings.anthropic_api_key or "",  # none would mean: find a login on this PC
        base_url=CLAUDE_BASE_URL,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    model = settings.claude_model
    prompt = _user_prompt(question, context)
    reservation = await _reserve(db, "claude", model, prompt)
    try:
        resp = await client.messages.create(
            model=model,
            max_tokens=settings.chat_max_answer_tokens,
            output_config={"effort": "low"},
            system=RAG_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        circuit_breakers.record_failure("claude")
        await _settle(db, reservation, "claude", model, failed=True)
        raise _Skip("Claude did not answer") from exc
    circuit_breakers.record_success("claude")
    await _settle(
        db, reservation, "claude", model, resp.usage.input_tokens, resp.usage.output_tokens
    )
    if getattr(resp, "stop_reason", None) == "refusal":
        raise _Skip("Claude declined to answer")
    answer = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    return answer, model


async def _ask_deepseek(db: AsyncSession, question: str, context: str) -> tuple[str, str]:
    client = AsyncOpenAI(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    model = settings.deepseek_model
    prompt = _user_prompt(question, context)
    reservation = await _reserve(db, "deepseek", model, prompt)
    try:
        resp = await client.chat.completions.create(
            model=model,
            temperature=0.1,
            max_tokens=settings.chat_max_answer_tokens,
            extra_body=DEEPSEEK_NO_THINKING,
            messages=[
                {"role": "system", "content": RAG_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        )
    except Exception as exc:
        circuit_breakers.record_failure("deepseek")
        await _settle(db, reservation, "deepseek", model, failed=True)
        raise _Skip("DeepSeek did not answer") from exc
    circuit_breakers.record_success("deepseek")
    in_tok = resp.usage.prompt_tokens if resp.usage else 0
    out_tok = resp.usage.completion_tokens if resp.usage else 0
    await _settle(db, reservation, "deepseek", model, in_tok, out_tok)
    return resp.choices[0].message.content or "", model


async def _post_local_chat(payload: dict[str, Any]) -> str:
    async with httpx.AsyncClient(timeout=LOCAL_TIMEOUT_SECONDS, trust_env=False) as client:
        resp = await client.post(f"{settings.ollama_base_url.rstrip('/')}/api/chat", json=payload)
        resp.raise_for_status()
        return str((resp.json().get("message") or {}).get("content", ""))


async def _ask_local_ai(question: str, context: str, model: str) -> tuple[str, str]:
    """Text-only chat with the local model while holding the background-work lock."""
    gpu_model = supports_images(model)
    payload = {
        "model": model,
        "stream": False,
        "keep_alive": settings.local_vlm_keep_alive if gpu_model else LOCAL_TEXT_KEEP_ALIVE,
        "options": {"temperature": 0.1, "num_ctx": 8192 if gpu_model else 4096},
        "messages": [
            {"role": "system", "content": RAG_SYSTEM_PROMPT},
            {"role": "user", "content": _user_prompt(question, context)},
        ],
    }
    try:
        await asyncio.wait_for(workload.heavy_lock.acquire(), LOCAL_LOCK_WAIT_SECONDS)
    except TimeoutError as exc:
        raise _Skip("local AI is busy with a background job") from exc
    try:
        if gpu_model:
            # Evict Docling/Whisper so 8 GB VRAM has headroom for the vision model.
            async with gpu_manager._heavy_lock:
                gpu_manager._unload_heavy_models()
                answer = await _post_local_chat(payload)
        else:
            answer = await _post_local_chat(payload)
    except Exception as exc:
        raise _Skip("local AI did not answer") from exc
    finally:
        workload.heavy_lock.release()
    return answer, f"local:{model}"


async def _attempt(
    level: str,
    db: AsyncSession,
    question: str,
    context: str,
    *,
    budget_ok: bool,
    local_model: str,
) -> tuple[str, str]:
    """One level: (answer, model_used), or raise _Skip with the reason."""
    if level == "local_ai":
        if not await local_ai_ready(local_model):
            raise _Skip("local AI is not installed")
        return await _ask_local_ai(question, context, local_model)
    if circuit_breakers.is_open(level):
        raise _Skip(f"{LEVEL_LABELS[level]} is paused after repeated errors")
    if not budget_ok:
        raise _Skip(OVER_LIMIT)
    if level == "claude":
        return await _ask_claude(db, question, context)
    return await _ask_deepseek(db, question, context)


def _fallback_note(reasons: list[str], *, private: bool, has_cloud_key: bool) -> str:
    if private:
        local = next((r for r in reasons if r.startswith("local AI")), "local AI is not set up")
        return f"Private files are answered on this computer only, and {local}."
    if not has_cloud_key and any(r == "local AI is not installed" for r in reasons):
        return "No AI is set up."
    if not reasons:
        return "No AI is set up."
    return " ".join(r[0].upper() + r[1:] + "." for r in reasons)


def _result(
    *,
    answer: str,
    model_used: str,
    method: str,
    note: str | None,
    citations: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "answer": answer,
        "model_used": model_used,
        "method": method,
        "note": note,
        # True when nothing left this computer (local AI or no AI at all).
        "is_private_local": method in ("local_ai", "passages"),
        "citations": citations,
    }


def _passage_fingerprint(items: list[tuple[Any, str]]) -> list[tuple[str, str]]:
    return [(str(ident), hashlib.sha256(text.encode("utf-8")).hexdigest()) for ident, text in items]


async def answer_scoped_question(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None = None,
    scope_id: uuid.UUID | None = None,
    provider: str = "auto",
    top_k: int | None = None,
) -> dict[str, Any]:
    """Privacy-aware answer over a Project, Personal Category or all tracked files.

    Never raises for a model problem: every failed level falls through to the next one and
    finally to the best-matching passages.
    """
    top_k = top_k or settings.chat_top_k
    chunk_rows, scope_sensitive = await _retrieve_scoped_chunks(
        db, question=question, scope_type=scope_type, scope_id=scope_id, top_k=top_k
    )
    pieces: list[tuple[Any, str, Asset]]  # (passage id, text, asset)
    if chunk_rows:
        chunk_rows = trim_to_budget(chunk_rows, _chunk_size, settings.chat_max_context_chars)
        context, citations = build_chunk_rag_context(chunk_rows)
        # The heading is in the prompt too, so the privacy check must see it.
        pieces = [
            (
                getattr(c, "id", None) or f"{a.id}:{c.chunk_index}",
                f"{c.heading or ''}\n{c.content}",
                a,
            )
            for c, a in chunk_rows
        ]
    else:
        assets, scope_sensitive = await _retrieve_scoped_assets(
            db, question=question, scope_type=scope_type, scope_id=scope_id, top_k=top_k
        )
        if not assets:
            return _result(
                answer=NO_MATCH_ANSWER,
                model_used="none",
                method="passages",
                note=None,
                citations=[],
            )
        assets = trim_to_budget(assets, _asset_size, settings.chat_max_context_chars)
        context, citations = build_rag_context(assets)
        pieces = [(a.id, a.extracted_text_preview or a.summary or "", a) for a in assets]

    local_roots, sensitive_ids = await _load_privacy_facts(db, [a for _i, _t, a in pieces])
    private = context_is_private(
        [(text, asset) for _i, text, asset in pieces],
        scope_sensitive=scope_sensitive,
        local_only_roots=local_roots,
        sensitive_asset_ids=sensitive_ids,
    )
    # What the owner types is sent with the passages, so it passes the same check.
    private = private or detect_sensitivity("", "", question, False)

    try:
        model = await current_model()
    except Exception:
        logger.warning("Could not tell which local AI model fits this computer.", exc_info=True)
        model = settings.local_text_model
    has_claude = bool(settings.anthropic_api_key)
    has_deepseek = bool(settings.deepseek_api_key)
    levels = decide_rag_levels(
        requested_provider=provider,
        is_private=private,
        strong_local=supports_images(model),
        has_claude=has_claude,
        has_deepseek=has_deepseek,
    )

    key = chat_cache.cache_key(
        question,
        scope_type,
        str(scope_id) if scope_id else None,
        provider,
        _passage_fingerprint([(ident, text) for ident, text, _a in pieces]),
    )
    cached = await chat_cache.get_cached(key)
    if cached:
        return _result(
            answer=cached["answer"],
            model_used=str(cached.get("model_used") or "cache"),
            method=cached["method"],
            note=cached.get("note"),
            citations=citations,
        )

    budget_ok = False
    if any(level != "local_ai" for level in levels):
        try:
            budget_ok = await can_spend_cloud(db)
        except Exception:
            logger.warning("Could not check today's cloud spending.", exc_info=True)

    reasons: list[str] = []
    for level in levels:
        try:
            answer, model_used = await _attempt(
                level, db, question, context, budget_ok=budget_ok, local_model=model
            )
        except _Skip as skip:
            reasons.append(skip.reason)
            continue
        except Exception as exc:
            logger.warning("Chat level %s failed: %s", level, exc)
            reasons.append(f"{LEVEL_LABELS[level]} did not answer")
            continue
        if not answer.strip():
            reasons.append(f"{LEVEL_LABELS[level]} gave an empty answer")
            continue
        done = _result(
            answer=answer, model_used=model_used, method=level, note=None, citations=citations
        )
        await chat_cache.put_cached(
            key, {"answer": answer, "model_used": model_used, "method": level, "note": None}
        )
        return done

    return _result(
        answer=build_passages_answer(citations),
        model_used="none",
        method="passages",
        note=_fallback_note(reasons, private=private, has_cloud_key=has_claude or has_deepseek),
        citations=citations,
    )
