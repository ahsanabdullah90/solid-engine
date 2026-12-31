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
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.answer import shown_summary
from app.config import settings
from app.db.models import (
    Asset,
    AssetChunk,
    AssetLink,
    Category,
    LinkTargetType,
    WatchedRoot,
)
from app.modules.chat import cache as chat_cache
from app.modules.chat.checked import NOT_FOUND, check_answer, removed_note
from app.services import cloud_door, workload
from app.services.cloud_door import CloudRefused, OverDailyLimit
from app.services.cost_guard import (
    can_spend_cloud,
)
from app.services.embeddings import GPU_MODEL, SMALL_MODEL, embed
from app.services.incidents import circuit_breakers
from app.services.llm_clients import (
    DEEPSEEK_NO_THINKING,
)
from app.services.local_ai import current_model, local_ai_ready, supports_images
from app.services.passage_search import find_passages
from app.services.privacy import (
    GateAnswer,
    cloud_filename,
    detect_sensitivity,
    lies_in,
    private_folders,
)
from app.services.read_result import NOT_THERE, READ_AGAIN, why_text_stays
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
    "Put the number of its source after every sentence: a sentence without one is not shown. "
    "Copy numbers, dates and amounts exactly as the excerpt writes them. "
    f"If the excerpts do not hold the answer, reply only with: {NOT_FOUND}"
)

# The least likeness of meaning that counts when no word of the question is there. The two search
# models put unrelated text at different distances. A careful start, set low so that a question in
# other words than the file's is still answered; to be set from likenesses measured on a PC.
CLOSE_ENOUGH = {SMALL_MODEL: 0.78, GPU_MODEL: 0.35}
EARLIER_LEAD = (
    "Earlier in this chat. It only explains what the question is about: every fact you state "
    "must come from the excerpts below, and you cite only their numbers."
)
PASSAGES_LEAD = "No AI answer for this question, so here are the passages that match best:"
NO_MATCH_ANSWER = NOT_FOUND
# Only a file's first passages were ever checked as a whole before anything could be sent: a later
# one is answered from on this computer only.
CLOUD_PASSAGES = 24
LATE_PASSAGE = (
    "A passage from far inside a long file is not sent to cloud AI, so this was answered on this "
    "computer."
)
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
        summary = shown_summary(asset.summary, private=bool(asset.private_found))
        snippet = (asset.extracted_text_preview or summary or "").strip()[:CHUNK_CHARS]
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
    lasting: bool = False,
) -> bool:
    """True if any passage must stay on this computer (checked per file, before the prompt exists).

    A passage is private when its folder is local-only, its path/name/preview or the passage text
    itself matches the sensitive patterns, or the file is linked to a sensitive category.
    With ``lasting``, only reasons that will still hold later count.
    """
    if scope_sensitive:
        return True
    for text, asset in items:
        if asset.root_id in local_only_roots or asset.id in sensitive_asset_ids:
            return True
        preview = asset.extracted_text_preview or ""
        if detect_sensitivity(asset.full_path, asset.filename, preview, False):
            return True
        why = why_text_stays(asset)
        # A file that only waits to be read again is no lasting reason (``lasting``).
        if why and not (lasting and why == READ_AGAIN):
            return True
        if text and detect_sensitivity("", "", text, False):
            return True
    return False


async def _load_privacy_facts(
    db: AsyncSession, assets: list[Asset]
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """(ids of local-only folders, ids of the files that stay here) for these files: those linked
    to a sensitive category, and those lying in a private folder whatever their record says."""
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
    folders = await private_folders(db)
    sensitive |= {a.id for a in assets if lies_in(a.full_path, folders)}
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
    stmt = select(Asset).where(Asset.status.notin_(NOT_THERE))

    if scope_type in ("PROJECT", "CATEGORY") and scope_id is not None:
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
        near = Asset.embedding.cosine_distance(query_vec) <= 1.0 - CLOSE_ENOUGH.get(
            model or "", 0.0
        )
        vec_stmt = (
            stmt.where(Asset.embedding.is_not(None), Asset.embedding_model == model, near)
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

    return _fuse(vector_rows, keyword_rows, lambda a: a.id, top_k), scope_sensitive


async def _retrieve_scoped_chunks(
    db: AsyncSession,
    *,
    question: str,
    scope_type: str | None,
    scope_id: uuid.UUID | None,
    top_k: int,
) -> tuple[list[tuple[AssetChunk, Asset]], bool]:
    """Top-K passages inside the scope (the search's own function) and whether it is sensitive."""
    scope = None
    scope_sensitive = False
    if scope_type in ("PROJECT", "CATEGORY") and scope_id is not None:
        scope = (LinkTargetType(scope_type), scope_id)
        if scope_type == "CATEGORY":
            scope_sensitive = await _category_is_private(db, scope_id)

    model, vecs = await embed([question], query=True, priority="interactive")
    passages = await find_passages(
        db,
        question,
        vector=vecs[0] if vecs else None,
        model=model,
        limit=top_k,
        scope=scope,
    )
    close = [
        p
        for p in passages
        if set(p.reasons) != {"meaning"}
        or (p.similarity or 0.0) >= CLOSE_ENOUGH.get(model or "", 0.0)
    ]
    return [(p.chunk, p.asset) for p in close], scope_sensitive


# --------------------------------------------------------------------------- the levels
def _user_prompt(question: str, context: str) -> str:
    return f"Context:\n{context}\n\nQuestion: {question}"


async def _send(
    provider: cloud_door.Provider,
    answer: GateAnswer,
    files: list[str],
    about: list[uuid.UUID],
    request: dict[str, Any],
) -> Any:
    """One chat request through the cloud door; any reason it has no answer skips the level."""
    label = LEVEL_LABELS[provider]
    try:
        response = await cloud_door.send(
            provider,
            answer=answer,
            purpose="chat answer",
            files=files,
            about=about,
            request=request,
        )
    except OverDailyLimit as exc:
        raise _Skip(OVER_LIMIT) from exc
    except CloudRefused as exc:
        raise _Skip(f"{label} may not be sent this") from exc
    except Exception as exc:
        circuit_breakers.record_failure(provider)
        raise _Skip(f"{label} did not answer") from exc
    circuit_breakers.record_success(provider)
    return response


async def _ask_claude(
    question: str, context: str, answer: GateAnswer, files: list[str], about: list[uuid.UUID]
) -> tuple[str, str]:
    model = settings.claude_model
    resp = await _send(
        "claude",
        answer,
        files,
        about,
        {
            "model": model,
            "max_tokens": settings.chat_max_answer_tokens,
            "output_config": {"effort": "low"},
            "system": RAG_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": _user_prompt(question, context)}],
        },
    )
    if getattr(resp, "stop_reason", None) == "refusal":
        raise _Skip("Claude declined to answer")
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    return text, model


async def _ask_deepseek(
    question: str, context: str, answer: GateAnswer, files: list[str], about: list[uuid.UUID]
) -> tuple[str, str]:
    model = settings.deepseek_model
    resp = await _send(
        "deepseek",
        answer,
        files,
        about,
        {
            "model": model,
            "temperature": 0.1,
            "max_tokens": settings.chat_max_answer_tokens,
            "extra_body": DEEPSEEK_NO_THINKING,
            "messages": [
                {"role": "system", "content": RAG_SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(question, context)},
            ],
        },
    )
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
    question: str,
    context: str,
    *,
    answer: GateAnswer,
    files: list[str],
    about: list[uuid.UUID],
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
        return await _ask_claude(question, context, answer, files, about)
    return await _ask_deepseek(question, context, answer, files, about)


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
    history: str = "",
    search_question: str | None = None,
    stays_here: bool = False,
    stays_for_good: bool = False,
    history_files: list[str] | None = None,
    history_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """Privacy-aware answer over a Project, Personal Category or all tracked files.

    Never raises for a model problem: every failed level falls through to the next one and
    finally to the best-matching passages.

    In a kept chat ``history`` is what was said before, ``search_question`` adds the question
    before this one, and ``stays_here`` keeps the answer on this computer because of an earlier
    turn (``history_files`` are the names of the files those turns used). The result then also
    says ``used_files`` (the ids of every file this turn saw) and ``private_context``: something
    private was used, and not only a file that waits to be read again.
    """
    top_k = top_k or settings.chat_top_k
    chunk_rows, scope_sensitive = await _retrieve_scoped_chunks(
        db,
        question=search_question or question,
        scope_type=scope_type,
        scope_id=scope_id,
        top_k=top_k,
    )
    room = settings.chat_max_context_chars - len(history)
    pieces: list[tuple[Any, str, Asset]]  # (passage id, text, asset)
    if chunk_rows:
        chunk_rows = trim_to_budget(chunk_rows, _chunk_size, room)
        context, citations = build_chunk_rag_context(chunk_rows)
        sources = [build_chunk_rag_context([row])[0].removeprefix("[1] ") for row in chunk_rows]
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
            db,
            question=search_question or question,
            scope_type=scope_type,
            scope_id=scope_id,
            top_k=top_k,
        )
        if not assets:
            nothing = _result(
                answer=NO_MATCH_ANSWER,
                model_used="none",
                method="passages",
                note=None,
                citations=[],
            )
            asked = stays_for_good or scope_sensitive
            asked = asked or detect_sensitivity("", "", question, False)
            return {**nothing, "private_context": asked, "used_files": []}
        assets = trim_to_budget(assets, _asset_size, room)
        context, citations = build_rag_context(assets)
        sources = [build_rag_context([asset])[0].removeprefix("[1] ") for asset in assets]
        pieces = [(a.id, a.extracted_text_preview or a.summary or "", a) for a in assets]

    local_roots, sensitive_ids = await _load_privacy_facts(db, [a for _i, _t, a in pieces])
    asked = detect_sensitivity("", "", question, False)

    def private_by(*, lasting: bool) -> bool:
        return context_is_private(
            [(text, asset) for _i, text, asset in pieces],
            scope_sensitive=scope_sensitive,
            local_only_roots=local_roots,
            sensitive_asset_ids=sensitive_ids,
            lasting=lasting,
        )

    private = private_by(lasting=False)
    # A passage from far into a long file is never sent; an answer from it repeats it for good.
    held_back = any(c.chunk_index >= CLOUD_PASSAGES for c, _a in chunk_rows)
    late = not private and held_back
    # What the owner types is sent with the passages, so it passes the same check.
    private = private or late or asked or stays_here
    seen = {
        "private_context": private_by(lasting=True) or held_back or asked or stays_for_good,
        "used_files": sorted({str(a.id) for _i, _t, a in pieces}),
    }
    if history:
        context = f"{EARLIER_LEAD}\n{history}\n\nExcerpts:\n{context}"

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
        _passage_fingerprint(
            [(ident, text) for ident, text, _a in pieces]
            + ([("history", history)] if history else [])
        ),
    )
    cached = await chat_cache.get_cached(key)
    if cached and cached.get("checked"):
        before = _result(
            answer=cached["answer"],
            model_used=str(cached.get("model_used") or "cache"),
            method=cached["method"],
            note=cached.get("note"),
            citations=[] if cached["answer"] == NOT_FOUND else citations,
        )
        return {**before, **seen}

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
                level,
                question,
                context,
                answer=GateAnswer(private=private),
                files=list(
                    dict.fromkeys([a.filename for _i, _t, a in pieces] + (history_files or []))
                ),
                about=list({a.id for _i, _t, a in pieces} | set(history_ids or [])),
                budget_ok=budget_ok,
                local_model=model,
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
        # Checked against exactly what the AI was given, before anyone sees it.
        answer, removed = check_answer(answer, sources)
        if not answer:
            # Nothing of it can be shown, which says nothing about what the files hold.
            reasons.append(f"{LEVEL_LABELS[level]} gave an answer your files do not back")
            continue
        note = (
            " ".join(filter(None, [LATE_PASSAGE if late else None, removed_note(removed)])) or None
        )
        await chat_cache.put_cached(
            key,
            {
                "answer": answer,
                "model_used": model_used,
                "method": level,
                "note": note,
                "checked": True,
            },
        )
        done = _result(
            answer=answer,
            model_used=model_used,
            method=level,
            note=note,
            citations=[] if answer == NOT_FOUND else citations,
        )
        return {**done, **seen}

    last = _result(
        answer=build_passages_answer(citations),
        model_used="none",
        method="passages",
        note=LATE_PASSAGE + " " + " ".join(r[0].upper() + r[1:] + "." for r in reasons)
        if late
        else _fallback_note(reasons, private=private, has_cloud_key=has_claude or has_deepseek),
        citations=citations,
    )
    return {**last, **seen}
