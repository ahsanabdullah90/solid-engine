from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from langgraph.types import interrupt
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import suggestions
from app.db.ids import parse_uuid_safe
from app.db.models import (
    ActionProposal,
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    LinkSource,
    LinkTargetType,
    Project,
    ProjectStatus,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal
from app.modules.sorting import sort_cache
from app.modules.sorting.classification import candidates_fingerprint, normalize_classification
from app.modules.sorting.local_classifier import local_vlm_classify_node
from app.modules.sorting.state import FileProcessingState
from app.services.approvals import (
    allowed_move_roots,
    carry_out_decision,
    file_fingerprint,
    is_allowed_move_folder,
    learn_from,
)
from app.services.cloud_door import OverDailyLimit
from app.services.event_bus import publish_event
from app.services.executor import free_destination
from app.services.extractors import IMAGE_EXTENSIONS
from app.services.forget import gone_meanwhile
from app.services.llm_clients import (
    classify_with_deepseek,
    review_with_claude,
)
from app.services.module_state import (
    CLOUD_AGAIN_MARK,
    CLOUD_ANSWERED_KEY,
    CLOUD_LIMIT_MARK,
    clear_skipped,
    mark_skipped,
)
from app.services.naming import wanted_name
from app.services.privacy import (
    GateAnswer,
    checked_picture,
    cloud_consent_block,
    detect_sensitivity,
    in_private_folder,
    in_private_place,
    is_text_sensitive,
    lies_in,
    linked_to_private_category,
    picture_text_cut,
    private_folders,
    private_targets,
    read_again,
)
from app.services.read_result import why_text_stays
from app.services.workload import load_settings

logger = logging.getLogger("solid_engine.graph")


def _shown_destination(folder: Path, asset: Asset) -> str:
    """Where a proposal says the file will go. An approval moves it to exactly this name."""
    wanted = folder / asset.filename
    return str(wanted if Path(asset.full_path) == wanted else free_destination(wanted))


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
        kept = await in_private_folder(db, asset)

        projects = list(
            (await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))).all()
        )
        categories = list((await db.scalars(select(Category))).all())
        # Which names may be named is only worked out when a cloud model could be asked at all.
        # Otherwise every candidate is marked private, so that a mistake sends nothing.
        cloud_possible = bool(
            (settings.anthropic_api_key or settings.deepseek_api_key) and not kept
        )
        private = await private_targets(db) if cloud_possible else None

        candidates: list[dict[str, Any]] = [
            {
                "target_type": "PROJECT",
                "target_id": str(p.id),
                "name": p.name,
                "description": p.description or "",
                "canonical_folder": p.canonical_folder,
                "keywords": p.keywords,
                # The sort on this PC sees every name; a cloud model never sees a private one.
                **({"private": True} if private is None or p.id in private else {}),
            }
            for p in projects
        ] + [
            {
                "target_type": "CATEGORY",
                "target_id": str(c.id),
                "name": c.name,
                "description": c.description or "",
                "is_sensitive": c.is_sensitive,
                **({"private": True} if private is None or c.id in private else {}),
            }
            for c in categories
        ]

        return {
            "root_local_only": kept,
            "filename": asset.filename,
            "full_path": asset.full_path,
            "ext": asset.ext,
            "preview": asset.extracted_text_preview or "",
            "is_image": asset.ext.lower() in IMAGE_EXTENSIONS,
            "candidates": candidates,
            "sha256": asset.sha256,
            "waiting_to_be_read": asset.status == AssetStatus.NEW,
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
            if asset is not None and why_text_stays(asset):
                sensitive = True
            if asset is not None and not sensitive and state.get("is_image"):  # sent whole
                rest = await db.scalars(
                    select(AssetChunk.content).where(AssetChunk.asset_id == asset.id)
                )
                sensitive = is_text_sensitive("\n".join(rest.all()))
                sensitive = sensitive or await picture_text_cut(db, asset)
    if needs_consent or state.get("waiting_to_be_read"):  # not read since it changed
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
    if state.get("read_again"):
        return "done"
    if state.get("classification"):
        return "apply_or_propose"
    if settings.deepseek_api_key and not state.get("deepseek_tried"):
        return "deepseek_classify"
    return "local_classify"


def _public_candidates(state: FileProcessingState) -> list[dict[str, Any]]:
    """What a cloud model may choose from. With nothing left, it is not called."""
    return [c for c in state.get("candidates", []) if not c.get("private")]


def _gate_answer(state: FileProcessingState, *, picture_checked: bool = False) -> GateAnswer:
    """What `privacy_gate_node` found. A file it did not look at counts as private."""
    return GateAnswer(private=state.get("is_sensitive", True), picture_checked=picture_checked)


async def local_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Delegate local classification to the upgraded local VLM + heuristic fallback node."""
    return await local_vlm_classify_node(state)


async def deepseek_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Backup cloud pass (Claude Haiku is first). Any problem: no result, the graph falls back to local AI."""
    return {**await _deepseek_classify(state), "deepseek_tried": True}


async def _deepseek_classify(state: FileProcessingState) -> FileProcessingState:
    public = _public_candidates(state)
    if not public:
        return {}
    try:
        result, _, _ = await classify_with_deepseek(
            filename=state["filename"],
            full_path=state["full_path"],
            preview=state.get("preview", ""),
            candidates=public,
            about=[uuid.UUID(state["asset_id"])],
            answer=_gate_answer(state),
        )
    except OverDailyLimit:
        logger.warning("Daily API spend cap reached; falling back to local AI.")
        return {"cloud_limited": True}
    except Exception as exc:
        logger.warning("DeepSeek failed (%s); falling back to local AI.", exc)
        return {"cloud_failed": True}
    if not result:
        return {"cloud_declined": True}
    return {
        "classification": normalize_classification(result, public),
        "classification_source": LinkSource.DEEPSEEK.value,
        "sort_method": "deepseek",
    }


async def _keep_deepseek_answer(state: FileProcessingState) -> None:
    cls = state.get("classification") or {}
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(state["asset_id"]))
        if asset:
            await suggestions.record(
                db,
                asset,
                cls.get("target_type"),
                cls.get("target_id"),
                _confidence(cls.get("confidence")),
                "deepseek",
            )
            await db.commit()


async def claude_escalate_node(state: FileProcessingState) -> FileProcessingState:
    """Claude Haiku: the first cloud pass. A failure keeps the earlier result, if any."""
    if state.get("classification_source") == LinkSource.DEEPSEEK.value:
        await _keep_deepseek_answer(state)  # before Claude's answer takes its place
    return {**await _claude_escalate(state), "claude_tried": True}


async def _claude_escalate(state: FileProcessingState) -> FileProcessingState:
    public = _public_candidates(state)
    if not public:
        return {}
    async with AsyncSessionLocal() as db:
        image = None
        if state.get("is_image"):
            asset = await db.get(Asset, uuid.UUID(state["asset_id"]))
            if asset is None:
                return {}
            image, changed = await checked_picture(db, asset)
            if image is None and changed:
                await read_again(db, asset.id)
                return {"read_again": True}
        try:
            result, _, _ = await review_with_claude(
                filename=state["filename"],
                full_path=state["full_path"],
                preview=state.get("preview", ""),
                candidates=public,
                prior_result=state.get("classification"),
                image=image,
                about=[uuid.UUID(state["asset_id"])],
                # `image` is what `checked_picture` gave above.
                answer=_gate_answer(state, picture_checked=image is not None),
            )
        except OverDailyLimit:
            logger.warning("Daily API spend cap reached; skipping Claude.")
            return {"cloud_limited": True}
        except Exception as exc:
            logger.warning("Claude failed (%s); keeping the earlier result, if any.", exc)
            return {"cloud_failed": True}
        if not result:  # declined to answer
            return {"cloud_declined": True}
        return {
            "classification": normalize_classification(result, public),
            "classification_source": LinkSource.CLAUDE.value,
            "sort_method": "claude",
        }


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


async def _would_leave_private(db: AsyncSession, asset: Asset, folder: Path) -> bool:
    """True if a file of a private (or unknown) watched folder would go to one that is not."""
    if not await in_private_place(db, asset):
        return False
    return not lies_in(str(folder), await private_folders(db))


IT_STAYS_PRIVATE = "It stays private: nothing from it is sent to a cloud AI."


async def _intake_folders(db: AsyncSession) -> list[Path]:
    intakes = WatchedRoot.is_intake.is_(True)
    if not await db.scalar(select(WatchedRoot.id).where(intakes).limit(1)):
        return []
    found = await db.scalars(select(WatchedRoot.root_path).where(intakes))
    return [Path(path).resolve() for path in found]


async def _planned_move(
    db: AsyncSession,
    asset: Asset,
    target: Project | Category,
    suggested: str | None,
    *,
    suggest_only: bool,
    by_rule: bool,
    from_intake: bool = False,
) -> tuple[str | None, str]:
    """Where a proposal would move this file, if anywhere, and what to say about the name.

    A project with a template names the file itself (`wanted_name`). The template is the
    owner's own, so it also applies when local AI only suggested the project. A rename is a
    move: whatever this answers only ever becomes a proposal.
    """
    folder = None if suggest_only else suggested
    if not isinstance(target, Project) or not (target.folder_template or target.name_template):
        safe = None if suggest_only else await _safe_move_folder(db, asset, suggested)
        if safe is None:
            return None, ""
        leaves = from_intake and await _would_leave_private(db, asset, safe)
        return _shown_destination(safe, asset), IT_STAYS_PRIVATE if leaves else ""

    roots = await allowed_move_roots(db)
    own = is_allowed_move_folder(folder, roots)
    home = is_allowed_move_folder(target.canonical_folder, roots)
    # A rule's own move folder is the owner's word for where the file goes. Otherwise it is the
    # project's folder, and only there does the folder template make folders.
    base = own if by_rule and own else home
    in_project = base is not None and base == home
    if base is None:
        base = own or Path(asset.full_path).parent.resolve()
    wanted = wanted_name(
        asset.filename,
        asset.extracted_text_preview or "",
        asset.file_modified_at,
        project=target.name,
        folder_template=target.folder_template if in_project else None,
        name_template=target.name_template,
    )
    final = is_allowed_move_folder(str(base.joinpath(*wanted.folder_parts)), roots)
    if final is None or not final.is_relative_to(base):  # a link inside that leads elsewhere
        return None, ""
    here = Path(asset.full_path).parent.resolve()
    notes = list(wanted.notes)
    # A date taken from the file changes when the file does: it must not move the file again.
    dated = re.search(r"\{(?:year|month|date)\}", target.folder_template or "")
    if in_project and dated and wanted.date_source == "file" and here.is_relative_to(base):
        final = here
    if from_intake:  # the file keeps the intake folder's privacy wherever it goes
        if final != here and await _would_leave_private(db, asset, final):
            notes.append(IT_STAYS_PRIVATE)
    elif not (by_rule and own) and final != here and await _would_leave_private(db, asset, final):
        final = here
        notes.append("The file stays where it is: the other folder is not private.")
    destination = final / wanted.filename
    if destination in (Path(asset.full_path), Path(asset.full_path).resolve()):
        return None, " ".join(notes)
    return str(free_destination(destination)), " ".join(notes)


async def _move_was_undone(
    db: AsyncSession, asset: Asset, folder: Path, new_name: str | None = None
) -> bool:
    """The owner took this move back: it is not offered again. For a move that means into this
    folder; for a rename in place (`new_name`) only the same name."""
    moves = await db.scalars(
        select(AuditLog.dest_path).where(
            AuditLog.action_type == "MOVE",
            AuditLog.reverted_at.is_not(None),
            AuditLog.details["asset_id"].astext == str(asset.id),
        )
    )
    taken_back = [Path(dest) for dest in moves.all() if dest]
    if new_name is not None:
        return folder / new_name in taken_back
    return any(dest.parent == folder for dest in taken_back)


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
    payload = {**payload, **await file_fingerprint(asset)}
    if await gone_meanwhile(db, [asset.id]):
        await db.commit()
        return {"proposal_id": None, "final_status": "MISSING_ASSET"}
    # One sort of a file at a time from here on, so two cannot both leave a card open.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"proposal:{asset.id}"))))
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


async def _owner_removed(
    db: AsyncSession, asset_id: uuid.UUID, target_type: LinkTargetType, target_id: uuid.UUID
) -> bool:
    """Whether the owner took this same link away and has not made it again since."""
    removed = select(AuditLog.id).where(
        AuditLog.action_type == "LINK_REMOVED",
        AuditLog.details["asset_id"].astext == str(asset_id),
        AuditLog.details["target_type"].astext == target_type.value,
        AuditLog.details["target_id"].astext == str(target_id),
    )
    if not await db.scalar(removed.limit(1)):
        return False
    by_hand = select(AssetLink.id).where(
        AssetLink.asset_id == asset_id,
        AssetLink.target_type == target_type,
        AssetLink.target_id == target_id,
        AssetLink.verified_by_user.is_(True),
    )
    return not await db.scalar(by_hand.limit(1))


async def _note_cloud_answered(db: AsyncSession) -> None:
    """Kept with the caller's commit. One statement, as several sorts run at once."""
    now = time.time()
    await db.execute(
        insert(AppSetting)
        .values(key=CLOUD_ANSWERED_KEY, value=now)
        .on_conflict_do_update(index_elements=[AppSetting.key], set_={"value": now})
    )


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

    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(state["asset_id"]))
        if not asset or await gone_meanwhile(db, [asset.id]):
            return {"final_status": "MISSING_ASSET"}

        # The app's own answer only because the cloud did not: sorted again once it answers.
        # It is not kept as this content's answer. A private file never gets the mark.
        declined = state.get("cloud_declined", False)  # an answer, if not a sorting
        stand_in = (
            method in ("guess", "local_ai")
            and state.get("cloud_failed", False)
            and not declined
            and not state.get("is_sensitive", True)
        )
        if stand_in:
            mark_skipped(asset, CLOUD_AGAIN_MARK)
        elif declined or state.get("is_sensitive", True) or method not in ("guess", "local_ai"):
            clear_skipped(asset, CLOUD_AGAIN_MARK)
        # Only a real failure may use up one of the file's tries.
        if state.get("cloud_limited", False) and not state.get("cloud_failed", False):
            mark_skipped(asset, CLOUD_LIMIT_MARK)
        else:
            clear_skipped(asset, CLOUD_LIMIT_MARK)

        if declined or method in ("deepseek", "claude"):
            await _note_cloud_answered(db)

        if method in ("deepseek", "claude", "local_ai") and not stand_in:
            await sort_cache.put_cached(
                state.get("sha256"),
                candidates_fingerprint(state.get("candidates", [])),
                cls,
                method,
            )

        # Kept however sure it is, to count later how often each way of sorting is right.
        await suggestions.record(
            db,
            asset,
            target_type,
            target_id,
            conf,
            made_by or source_enum.value.lower(),
            cls.get("rule_id") if source_enum == LinkSource.RULE else None,
        )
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

            root_id = getattr(asset, "root_id", None)
            source = await db.get(WatchedRoot, root_id) if root_id else None
            from_intake = bool(source and source.is_intake)
            destination, naming_note = await _planned_move(
                db,
                asset,
                target_obj,
                suggested_folder,
                suggest_only=suggest_only,
                by_rule=source_enum == LinkSource.RULE,
                from_intake=from_intake,
            )
            if destination is not None:
                to = Path(destination)
                # Nothing is moved into an intake folder from elsewhere.
                drops = [f for f in await _intake_folders(db) if to.resolve().is_relative_to(f)]
                if drops and to.parent.resolve() != Path(asset.full_path).parent.resolve():
                    destination = None
            if destination is not None:
                to = Path(destination)
                renaming = to.parent == Path(asset.full_path).parent
                if await _move_was_undone(db, asset, to.parent, to.name if renaming else None):
                    destination = None  # filing is still offered; the move they took back is not
            target_name = getattr(target_obj, "name", None)

            # Manual approvals: nothing is linked or moved until the user approves it in the
            # Inbox. The user's own switched-on rules still apply on their own. A link the
            # user removed is only ever proposed again, also for a rule.
            removed = await _owner_removed(db, asset.id, target_enum, target_uuid)
            # A project's own limit only decides whether it is filed without asking.
            own_limit = (
                target_obj.auto_limit
                if isinstance(target_obj, Project) and source_enum != LinkSource.RULE
                else None
            )
            manual = (
                removed
                or (own_limit is not None and conf < own_limit)
                or from_intake  # every filing of a dropped file waits for a yes, rules too
                or (
                    source_enum != LinkSource.RULE
                    and (suggest_only or (await load_settings(db)).approval_mode == "manual")
                )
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
                if destination is not None:
                    payload["destination_path"] = destination
                return await _create_proposal(
                    db,
                    state,
                    asset,
                    ProposalActionType.MOVE if destination is not None else ProposalActionType.LINK,
                    payload,
                    ("You removed this link before. " if removed else "")
                    + (cls.get("rationale") or f"Suggested: {target_name}")
                    + (f" {naming_note}" if naming_note else ""),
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
            if destination is not None:
                return await _create_proposal(
                    db,
                    state,
                    asset,
                    ProposalActionType.MOVE,
                    {
                        "source_path": asset.full_path,
                        "destination_path": destination,
                        "target_type": target_type,
                        "target_id": str(target_uuid),
                        "target_name": target_name,
                        "method": made_by,
                    },
                    (cls.get("rationale") or "AI-suggested project folder organization")
                    + (f" {naming_note}" if naming_note else ""),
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
    """Carry out the owner's answer, then learn from a move that was made."""
    proposal_id = state.get("proposal_id")
    result = await carry_out_decision(proposal_id, state.get("human_decision") or {})
    if result["final_status"] == "EXECUTED":
        await learn_from(uuid.UUID(proposal_id))
    return cast(FileProcessingState, result)
