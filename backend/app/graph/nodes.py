from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    Category,
    LinkSource,
    LinkTargetType,
    Project,
    ProjectStatus,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.graph.local_classifier import local_vlm_classify_node
from app.graph.state import FileProcessingState
from app.services import sort_cache
from app.services.classification import candidates_fingerprint, normalize_classification
from app.services.cost_guard import estimate_call_usd, reserve_cloud_call, settle_cloud_call
from app.services.event_bus import publish_event
from app.services.executor import SafeExecutionError, SafeExecutor
from app.services.extractors import IMAGE_EXTENSIONS
from app.services.feedback_learning import learn_from_approval
from app.services.hashing import compute_sha256, openable_path
from app.services.llm_clients import (
    CLAUDE_MAX_TOKENS,
    DEEPSEEK_MAX_TOKENS,
    classify_with_deepseek,
    review_with_claude,
)
from app.services.privacy import (
    cloud_consent_block,
    is_private_content,
    linked_to_private_category,
)
from app.services.workload import load_settings

logger = logging.getLogger("solid_engine.graph")


def detect_sensitivity(full_path: str, filename: str, preview: str, root_local_only: bool) -> bool:
    """Pure privacy gate: flags sensitive personal/financial/identity content for local-only handling."""
    return is_private_content(root_local_only, f"{full_path}\n{filename}\n{preview}")


def parse_uuid_safe(value: Any) -> uuid.UUID | None:
    """Safely parse a UUID value, returning None if malformed."""
    if value is None:
        return None
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def is_allowed_move_folder(folder: str | None, allowed_roots: list[str]) -> Path | None:
    """Verify a suggested move folder resolves inside an active WatchedRoot or Project folder."""
    if not folder or not isinstance(folder, str):
        return None
    try:
        candidate = Path(folder).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    for root_str in allowed_roots:
        if not root_str:
            continue
        try:
            root_path = Path(root_str).resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        if candidate == root_path or candidate.is_relative_to(root_path):
            return candidate
    return None


def _confidence(value: Any) -> float:
    """A model's confidence as a float; anything unusable counts as 0.0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if number == number else 0.0  # NaN -> 0.0


def decide_route_after_deepseek(state: FileProcessingState) -> str:
    """After DeepSeek: no result -> local AI; unsure or image + Claude key -> Claude; else apply."""
    cls = state.get("classification")
    if not cls:
        return "local_classify"
    conf = _confidence(cls.get("confidence"))
    is_image = bool(state.get("is_image"))

    if (
        (
            is_image
            or settings.escalate_confidence_threshold
            <= conf
            < settings.auto_link_confidence_threshold
        )
        and settings.anthropic_api_key
        and not state.get("claude_tried")
    ):
        return "claude_escalate"
    return "apply_or_propose"


async def load_context_node(state: FileProcessingState) -> FileProcessingState:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(state["asset_id"]))
        if not asset:
            return {"final_status": "MISSING_ASSET"}
        root = await db.get(WatchedRoot, asset.root_id)

        projects = list(
            (await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))).all()
        )
        categories = list((await db.scalars(select(Category))).all())

        candidates: list[dict[str, Any]] = [
            {
                "target_type": "PROJECT",
                "target_id": str(p.id),
                "name": p.name,
                "description": p.description or "",
                "canonical_folder": p.canonical_folder,
                "keywords": p.keywords,
            }
            for p in projects
        ] + [
            {
                "target_type": "CATEGORY",
                "target_id": str(c.id),
                "name": c.name,
                "description": c.description or "",
                "is_sensitive": c.is_sensitive,
            }
            for c in categories
        ]

        return {
            "root_local_only": bool(root.local_only) if root else False,
            "filename": asset.filename,
            "full_path": asset.full_path,
            "ext": asset.ext,
            "preview": asset.extracted_text_preview or "",
            "is_image": asset.ext.lower() in IMAGE_EXTENSIONS,
            "candidates": candidates,
            "sha256": asset.sha256,
        }


async def privacy_gate_node(state: FileProcessingState) -> FileProcessingState:
    """Flag private files, then reuse an earlier AI answer for the same content if there is one."""
    sensitive = detect_sensitivity(
        state.get("full_path", ""),
        state.get("filename", ""),
        state.get("preview", ""),
        bool(state.get("root_local_only", False)),
    )
    needs_consent = False
    if state.get("asset_id") and state.get("final_status") != "MISSING_ASSET":
        async with AsyncSessionLocal() as db:
            if not sensitive:
                sensitive = await linked_to_private_category(db, uuid.UUID(state["asset_id"]))
            asset = await db.get(Asset, uuid.UUID(state["asset_id"]))
            needs_consent = bool(asset is not None and await cloud_consent_block(db, asset))
    if needs_consent:
        sensitive = True
    update: FileProcessingState = {"is_sensitive": sensitive, "needs_consent": needs_consent}
    if state.get("final_status") == "MISSING_ASSET":
        return update
    hit = await sort_cache.get_cached(
        state.get("sha256"), candidates_fingerprint(state.get("candidates", []))
    )
    # Private files accept only answers that were made on this computer.
    if hit and (not sensitive or hit["method"] == "local_ai"):
        update.update(
            {
                "cache_hit": True,
                "classification": hit["classification"],
                "classification_source": _SOURCE_FOR_METHOD[hit["method"]],
                "sort_method": "cache",
                "cached_method": hit["method"],
            }
        )
    return update


_SOURCE_FOR_METHOD = {
    "deepseek": LinkSource.DEEPSEEK.value,
    "claude": LinkSource.CLAUDE.value,
    "local_ai": LinkSource.LOCAL_GPU.value,
}


def route_after_privacy(state: FileProcessingState) -> str:
    """Cache, then private -> local AI; normal -> Claude Haiku, else DeepSeek (backup), else local AI."""
    if state.get("final_status") == "MISSING_ASSET":
        return "done"
    if state.get("cache_hit"):
        return "apply_or_propose"
    if state.get("is_sensitive"):
        return "local_classify"
    if settings.anthropic_api_key:
        return "claude_escalate"
    return "deepseek_classify" if settings.deepseek_api_key else "local_classify"


def route_after_claude(state: FileProcessingState) -> str:
    """A Claude answer is used. With none, DeepSeek is the backup (once), then local AI."""
    if state.get("classification"):
        return "apply_or_propose"
    if settings.deepseek_api_key and not state.get("deepseek_tried"):
        return "deepseek_classify"
    return "local_classify"


async def local_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Delegate local classification to the upgraded local VLM + heuristic fallback node."""
    return await local_vlm_classify_node(state)


async def deepseek_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Backup cloud pass (Claude Haiku is first). Any problem: no result, the graph falls back to local AI."""
    return {**await _deepseek_classify(state), "deepseek_tried": True}


async def _deepseek_classify(state: FileProcessingState) -> FileProcessingState:
    async with AsyncSessionLocal() as db:
        reservation = await reserve_cloud_call(
            db,
            provider="deepseek",
            model=settings.deepseek_model,
            estimated_usd=estimate_call_usd(
                "deepseek",
                settings.deepseek_model,
                len(state.get("preview", "")) + len(state.get("candidates", [])) * 80,
                DEEPSEEK_MAX_TOKENS,
            ),
        )
        if reservation is None:
            logger.warning("Daily API spend cap reached; falling back to local AI.")
            return {}

        try:
            result, in_tok, out_tok = await classify_with_deepseek(
                filename=state["filename"],
                full_path=state["full_path"],
                preview=state.get("preview", ""),
                candidates=state.get("candidates", []),
            )
        except Exception as exc:
            await settle_cloud_call(
                db,
                reservation,
                provider="deepseek",
                model=settings.deepseek_model,
                input_tokens=0,
                output_tokens=0,
                failed=True,
            )
            logger.warning("DeepSeek failed (%s); falling back to local AI.", exc)
            return {}
        await settle_cloud_call(
            db,
            reservation,
            provider="deepseek",
            model=settings.deepseek_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
        if not result:
            return {}
        return {
            "classification": normalize_classification(result, state.get("candidates", [])),
            "classification_source": LinkSource.DEEPSEEK.value,
            "sort_method": "deepseek",
        }


async def claude_escalate_node(state: FileProcessingState) -> FileProcessingState:
    """Claude Haiku: the first cloud pass. A failure keeps the earlier result, if any."""
    return {**await _claude_escalate(state), "claude_tried": True}


async def _claude_escalate(state: FileProcessingState) -> FileProcessingState:
    async with AsyncSessionLocal() as db:
        reservation = await reserve_cloud_call(
            db,
            provider="claude",
            model=settings.claude_model,
            estimated_usd=estimate_call_usd(
                "claude",
                settings.claude_model,
                len(state.get("preview", "")) + len(state.get("candidates", [])) * 80,
                CLAUDE_MAX_TOKENS,
            ),
        )
        if reservation is None:
            logger.warning("Daily API spend cap reached; skipping Claude.")
            return {}

        img_path = state["full_path"] if state.get("is_image") else None
        try:
            result, in_tok, out_tok = await review_with_claude(
                filename=state["filename"],
                full_path=state["full_path"],
                preview=state.get("preview", ""),
                candidates=state.get("candidates", []),
                prior_result=state.get("classification"),
                image_path=img_path,
            )
        except Exception as exc:
            await settle_cloud_call(
                db,
                reservation,
                provider="claude",
                model=settings.claude_model,
                input_tokens=0,
                output_tokens=0,
                failed=True,
            )
            logger.warning("Claude failed (%s); keeping the earlier result, if any.", exc)
            return {}
        await settle_cloud_call(
            db,
            reservation,
            provider="claude",
            model=settings.claude_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
        if not result:  # declined to answer
            return {}
        return {
            "classification": normalize_classification(result, state.get("candidates", [])),
            "classification_source": LinkSource.CLAUDE.value,
            "sort_method": "claude",
        }


async def allowed_move_roots(db: AsyncSession) -> list[str]:
    """Folders a file may be moved into: enabled watched folders and active project folders."""
    active_roots = list(
        (await db.scalars(select(WatchedRoot.root_path).where(WatchedRoot.enabled.is_(True)))).all()
    )
    project_folders = list(
        (
            await db.scalars(
                select(Project.canonical_folder).where(
                    Project.status == ProjectStatus.ACTIVE,
                    Project.canonical_folder.is_not(None),
                )
            )
        ).all()
    )
    return [*active_roots, *[p for p in project_folders if p]]


async def _safe_move_folder(db: AsyncSession, asset: Asset, suggested: str | None) -> Path | None:
    """The suggested folder if it is inside a watched folder or project and not where it is."""
    if not suggested:
        return None
    allowed_roots = await allowed_move_roots(db)
    safe_folder = is_allowed_move_folder(suggested, allowed_roots)
    if safe_folder is None:
        logger.warning(
            "Rejected unsafe/outside suggested_move_folder=%r for asset %s.", suggested, asset.id
        )
        return None
    if safe_folder == Path(asset.full_path).parent.resolve():
        return None
    return safe_folder


async def _file_fingerprint(asset: Asset) -> dict[str, Any]:
    """What the file looked like when proposed; approval compares against it (stale proposals never move)."""
    path = openable_path(asset.full_path)
    if not await asyncio.to_thread(path.is_file):
        return {}
    stat = await asyncio.to_thread(path.stat)
    sha = await asyncio.to_thread(compute_sha256, path)
    return {
        "file_sha256": sha,
        "file_size": stat.st_size,
        "file_modified": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
    }


async def _proposal_is_stale(proposal: ActionProposal, asset: Asset) -> bool:
    """True if the file is gone, changed, or was never fingerprinted (older proposals: ask again)."""
    expected = proposal.payload.get("file_sha256")
    if not expected:
        return True
    path = openable_path(asset.full_path)
    if not await asyncio.to_thread(path.is_file):
        return True
    return await asyncio.to_thread(compute_sha256, path) != expected


async def _create_proposal(
    db: AsyncSession,
    state: FileProcessingState,
    asset: Asset,
    action: ProposalActionType,
    payload: dict,
    reason: str,
) -> FileProcessingState:
    """Record a proposal and pause this file's workflow until the user decides."""
    thread_id = state.get("thread_id") or f"asset-{asset.id}-{uuid.uuid4().hex[:8]}"
    payload = {**payload, **await _file_fingerprint(asset)}
    older = (
        await db.scalars(
            select(ActionProposal).where(
                ActionProposal.asset_id == asset.id,
                ActionProposal.status == ProposalStatus.PROPOSED,
            )
        )
    ).all()
    for old in older:
        old.status = ProposalStatus.EXPIRED  # one open proposal per file: the newest replaces it
        old.decided_at = datetime.now(UTC)
    proposal = ActionProposal(
        langgraph_thread_id=thread_id,
        asset_id=asset.id,
        action_type=action,
        payload=payload,
        reason=reason,
        status=ProposalStatus.PROPOSED,
    )
    db.add(proposal)
    await db.commit()
    await db.refresh(proposal)
    verb = "Move" if action == ProposalActionType.MOVE else "Link"
    await publish_event(
        "PROPOSAL_CREATED",
        "Approval needed",
        f"{verb} {asset.filename}",
        severity="info",
        payload={"proposal_id": str(proposal.id), "asset_id": str(asset.id)},
    )
    return {"proposal_id": str(proposal.id), "final_status": "AWAITING_APPROVAL"}


async def apply_or_propose_node(state: FileProcessingState) -> FileProcessingState:
    """Auto-link high-confidence metadata matches; park low-confidence in Inbox; stage moves for HITL."""
    cls = state.get("classification") or {}
    conf = _confidence(cls.get("confidence"))
    target_type = cls.get("target_type")
    target_id = cls.get("target_id")
    suggested_folder = cls.get("suggested_move_folder")
    source_enum = LinkSource(state.get("classification_source", LinkSource.DEEPSEEK.value))
    method = state.get("sort_method")
    made_by = state.get("cached_method") or method
    # Local AI only ever suggests: its answer always waits for the user, even in auto mode.
    suggest_only = made_by == "local_ai"

    if method in ("deepseek", "claude", "local_ai"):
        await sort_cache.put_cached(
            state.get("sha256"),
            candidates_fingerprint(state.get("candidates", [])),
            cls,
            method,
        )

    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(state["asset_id"]))
        if not asset:
            return {"final_status": "MISSING_ASSET"}

        asset.summary = cls.get("summary") or asset.summary
        if cls.get("tags"):
            asset.tags = cls["tags"]

        target_uuid = parse_uuid_safe(target_id)
        if (
            target_type in ("PROJECT", "CATEGORY")
            and target_uuid is not None
            and conf >= settings.auto_link_confidence_threshold
        ):
            target_enum = LinkTargetType(target_type)
            target_obj = (
                await db.get(Project, target_uuid)
                if target_enum == LinkTargetType.PROJECT
                else await db.get(Category, target_uuid)
            )
            if not target_obj:
                logger.warning(
                    "LLM returned non-existent %s target_id=%s for asset %s; parking in Inbox.",
                    target_type,
                    target_id,
                    asset.id,
                )
                asset.status = AssetStatus.INBOX
                await db.commit()
                return {"proposal_id": None, "final_status": "INBOX"}

            safe_folder = (
                None if suggest_only else await _safe_move_folder(db, asset, suggested_folder)
            )
            target_name = getattr(target_obj, "name", None)

            # Manual approvals: nothing is linked or moved until the user approves it in the
            # Inbox. The user's own switched-on rules still apply on their own.
            manual = source_enum != LinkSource.RULE and (
                suggest_only or (await load_settings(db)).approval_mode == "manual"
            )
            if manual:
                asset.status = AssetStatus.INBOX
                payload = {
                    "source_path": asset.full_path,
                    "target_type": target_type,
                    "target_id": str(target_uuid),
                    "target_name": target_name,
                    "confidence": round(conf, 3),
                    "method": made_by,
                }
                if safe_folder is not None:
                    payload["destination_path"] = str(safe_folder / asset.filename)
                return await _create_proposal(
                    db,
                    state,
                    asset,
                    ProposalActionType.MOVE if safe_folder is not None else ProposalActionType.LINK,
                    payload,
                    cls.get("rationale") or f"Suggested: {target_name}",
                )

            existing_link = await db.scalar(
                select(AssetLink).where(
                    AssetLink.asset_id == asset.id,
                    AssetLink.target_type == target_enum,
                    AssetLink.target_id == target_uuid,
                )
            )
            if not existing_link:
                db.add(
                    AssetLink(
                        asset_id=asset.id,
                        target_type=target_enum,
                        target_id=target_uuid,
                        confidence=conf,
                        rationale=cls.get("rationale"),
                        source=source_enum,
                        verified_by_user=False,
                    )
                )
            asset.status = AssetStatus.LINKED
            await db.commit()

            # Only pause for human approval if a validated physical disk move is suggested
            if safe_folder is not None:
                return await _create_proposal(
                    db,
                    state,
                    asset,
                    ProposalActionType.MOVE,
                    {
                        "source_path": asset.full_path,
                        "destination_path": str(safe_folder / asset.filename),
                        "target_type": target_type,
                        "target_id": str(target_uuid),
                        "target_name": target_name,
                        "method": made_by,
                    },
                    cls.get("rationale") or "AI-suggested project folder organization",
                )
            return {"proposal_id": None, "final_status": "LINKED"}

        # Below threshold: park in Zero-Orphan Inbox for 1-click user triage
        asset.status = AssetStatus.INBOX
        await db.commit()
        return {"proposal_id": None, "final_status": "INBOX"}


def route_after_apply(state: FileProcessingState) -> str:
    if state.get("proposal_id"):
        return "hitl_approval"
    return "done"


async def hitl_approval_node(state: FileProcessingState) -> FileProcessingState:
    """Pause the LangGraph thread via interrupt() until the user approves or rejects in the UI."""
    decision = interrupt(
        {
            "proposal_id": state["proposal_id"],
            "asset_id": state["asset_id"],
            "filename": state["filename"],
            "classification": state.get("classification"),
        }
    )
    return {"human_decision": decision}


async def execute_approved_node(state: FileProcessingState) -> FileProcessingState:
    """Execute approved filesystem mutations via SafeExecutor with SHA-256 verification and AuditLog."""
    decision = state.get("human_decision") or {}
    approved = bool(decision.get("approved", False))
    proposal_id = state.get("proposal_id")
    if not proposal_id:
        return {"final_status": "NO_PROPOSAL"}

    async with AsyncSessionLocal() as db:
        proposal = await db.get(ActionProposal, uuid.UUID(proposal_id))
        if not proposal:
            return {"final_status": "PROPOSAL_NOT_FOUND"}

        proposal.decided_at = datetime.now(UTC)
        if not approved:
            proposal.status = ProposalStatus.REJECTED
            await db.commit()
            return {"final_status": "REJECTED"}

        asset = await db.get(Asset, proposal.asset_id)
        if not asset:
            proposal.status = ProposalStatus.FAILED
            await db.commit()
            return {"final_status": "FAILED"}

        override = decision.get("override_destination")
        if (
            override
            and is_allowed_move_folder(str(Path(override).parent), await allowed_move_roots(db))
            is None
        ):
            # A typed destination must sit inside a watched or project folder. The proposal stays open.
            await db.rollback()
            return {"final_status": "DESTINATION_REFUSED"}

        # Renamed or moved since it was proposed: the old destination would undo that.
        renamed = (
            proposal.action_type == ProposalActionType.MOVE
            and proposal.payload.get("source_path", asset.full_path) != asset.full_path
        )
        if renamed or await _proposal_is_stale(proposal, asset):
            proposal.status = ProposalStatus.OUT_OF_DATE
            await db.commit()
            return {"final_status": "OUT_OF_DATE"}

        dest_path = override or proposal.payload.get("destination_path")
        try:
            if proposal.action_type == ProposalActionType.MOVE and dest_path:
                await SafeExecutor.move_asset(
                    db,
                    asset,
                    dest_path,
                    proposal_id=proposal.id,
                    reason=proposal.reason or "Approved move",
                )
            elif proposal.action_type == ProposalActionType.QUARANTINE:
                await SafeExecutor.quarantine_asset(
                    db,
                    asset,
                    proposal_id=proposal.id,
                    reason=proposal.reason or "Approved quarantine",
                )
        except SafeExecutionError as exc:
            # Nothing moved (open in another program, for example). The owner can sort it again.
            await db.rollback()
            proposal = await db.get(ActionProposal, uuid.UUID(proposal_id))
            if proposal:
                proposal.status = ProposalStatus.FAILED
                proposal.decided_at = datetime.now(UTC)
                await db.commit()
            return {"final_status": "MOVE_FAILED", "move_error": str(exc)}

        if proposal.payload.get("target_id") and asset.status == AssetStatus.INBOX:
            asset.status = AssetStatus.LINKED  # approved in manual mode: link it now
        proposal.status = ProposalStatus.EXECUTED
        await db.commit()
        try:
            await learn_from_approval(db, asset, proposal)
        except Exception:
            # The move already happened; failing to learn from it must not report it as failed.
            logger.warning("Could not learn from approved proposal %s", proposal_id, exc_info=True)
        return {"final_status": "EXECUTED"}
