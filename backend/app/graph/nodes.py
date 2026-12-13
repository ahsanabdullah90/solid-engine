from __future__ import annotations

import logging
import re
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
from app.services.cost_guard import can_spend_cloud, record_usage
from app.services.event_bus import publish_event
from app.services.executor import SafeExecutor
from app.services.extractors import IMAGE_EXTENSIONS
from app.services.feedback_learning import learn_from_approval
from app.services.llm_clients import classify_with_deepseek, review_with_claude
from app.services.workload import load_settings

logger = logging.getLogger("solid_engine.graph")

SENSITIVE_PATTERNS = re.compile(
    r"(passport|cnic|nadra|ssn|social.?security|iban|routing.?number|bank.?statement|"
    r"tax.?return|medical|prescription|lab.?report|password|recovery.?key|private.?key)",
    re.IGNORECASE,
)


def detect_sensitivity(full_path: str, filename: str, preview: str, root_local_only: bool) -> bool:
    """Pure privacy gate: flags sensitive personal/financial/identity content for local-only handling."""
    if root_local_only:
        return True
    combined = f"{full_path}\n{filename}\n{preview[:2000]}"
    return bool(SENSITIVE_PATTERNS.search(combined))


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


def decide_route_after_deepseek(state: FileProcessingState) -> str:
    """Conditional edge determining whether to escalate to Claude, auto-link, propose move, or inbox."""
    cls = state.get("classification") or {}
    conf = float(cls.get("confidence") or 0.0)
    is_image = bool(state.get("is_image"))

    if (
        is_image
        or settings.escalate_confidence_threshold <= conf < settings.auto_link_confidence_threshold
    ) and settings.anthropic_api_key:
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
        }


async def privacy_gate_node(state: FileProcessingState) -> FileProcessingState:
    sensitive = detect_sensitivity(
        state.get("full_path", ""),
        state.get("filename", ""),
        state.get("preview", ""),
        bool(state.get("root_local_only", False)),
    )
    return {"is_sensitive": sensitive}


def route_after_privacy(state: FileProcessingState) -> str:
    if state.get("final_status") == "MISSING_ASSET":
        return "done"
    if state.get("is_sensitive"):
        return "local_classify"
    if not settings.deepseek_api_key:
        return "claude_escalate" if settings.anthropic_api_key else "local_classify"
    return "deepseek_classify"


async def local_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Delegate local classification to the upgraded local VLM + heuristic fallback node."""
    return await local_vlm_classify_node(state)


async def deepseek_classify_node(state: FileProcessingState) -> FileProcessingState:
    async with AsyncSessionLocal() as db:
        if not await can_spend_cloud(db):
            logger.warning("Daily API spend cap reached; falling back to local classifier.")
            return await local_classify_node(state)

        result, in_tok, out_tok = await classify_with_deepseek(
            filename=state["filename"],
            full_path=state["full_path"],
            preview=state.get("preview", ""),
            candidates=state.get("candidates", []),
        )
        await record_usage(
            db,
            provider="deepseek",
            model=settings.deepseek_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
        return {"classification": result, "classification_source": LinkSource.DEEPSEEK.value}


async def claude_escalate_node(state: FileProcessingState) -> FileProcessingState:
    async with AsyncSessionLocal() as db:
        if not await can_spend_cloud(db):
            logger.warning("Daily API spend cap reached; skipping Claude escalation.")
            return {}

        img_path = state["full_path"] if state.get("is_image") else None
        result, in_tok, out_tok = await review_with_claude(
            filename=state["filename"],
            full_path=state["full_path"],
            preview=state.get("preview", ""),
            candidates=state.get("candidates", []),
            prior_result=state.get("classification"),
            image_path=img_path,
        )
        await record_usage(
            db,
            provider="claude",
            model=settings.claude_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )
        return {"classification": result, "classification_source": LinkSource.CLAUDE.value}


async def _safe_move_folder(db: AsyncSession, asset: Asset, suggested: str | None) -> Path | None:
    """The suggested folder if it is inside a watched folder or project and not where it is."""
    if not suggested:
        return None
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
    allowed_roots = [*active_roots, *[p for p in project_folders if p]]
    safe_folder = is_allowed_move_folder(suggested, allowed_roots)
    if safe_folder is None:
        logger.warning(
            "Rejected unsafe/outside suggested_move_folder=%r for asset %s.", suggested, asset.id
        )
        return None
    if safe_folder == Path(asset.full_path).parent.resolve():
        return None
    return safe_folder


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
    conf = float(cls.get("confidence") or 0.0)
    target_type = cls.get("target_type")
    target_id = cls.get("target_id")
    suggested_folder = cls.get("suggested_move_folder")
    source_enum = LinkSource(state.get("classification_source", LinkSource.DEEPSEEK.value))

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

            safe_folder = await _safe_move_folder(db, asset, suggested_folder)
            target_name = getattr(target_obj, "name", None)

            # Manual approvals: nothing is linked or moved until the user approves it in the
            # Inbox. The user's own switched-on rules still apply on their own.
            manual = (
                source_enum != LinkSource.RULE
                and (await load_settings(db)).approval_mode == "manual"
            )
            if manual:
                asset.status = AssetStatus.INBOX
                payload = {
                    "source_path": asset.full_path,
                    "target_type": target_type,
                    "target_id": str(target_uuid),
                    "target_name": target_name,
                    "confidence": round(conf, 3),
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

        dest_path = decision.get("override_destination") or proposal.payload.get("destination_path")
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
                db, asset, proposal_id=proposal.id, reason=proposal.reason or "Approved quarantine"
            )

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
