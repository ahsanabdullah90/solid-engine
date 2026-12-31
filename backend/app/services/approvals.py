"""Carrying out an approved proposal: the only way a suggested move or quarantine happens.

Core, so no feature switch turns it off. A typed destination must be inside a watched or project
folder, and a file that was renamed or changed since the proposal is never moved.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import links
from app.db import suggestions
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    LinkTargetType,
    Project,
    ProjectStatus,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.services.executor import (
    ONE_ANSWER,
    PENDING,
    SafeExecutionError,
    SafeExecutor,
    make_the_link,
    settle_claim,
)
from app.services.folder_guard import in_own_folder, project_folder_refusal, protected_places
from app.services.hashing import compute_sha256, openable_path
from app.services.module_state import is_on
from app.services.root_marker import check_marker
from app.services.storage_places import full_path

logger = logging.getLogger(__name__)


def is_allowed_move_folder(folder: str | None, allowed_roots: list[str]) -> Path | None:
    """Verify a suggested move folder resolves inside an active WatchedRoot or Project folder."""
    if not folder or not isinstance(folder, str):
        return None
    candidate = full_path(folder)
    if candidate is None:
        return None
    if in_own_folder(candidate):
        return None  # the quarantine and the vault take files only through their own steps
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


def is_name_taken(destination: str, current: str) -> bool:
    """True if another file already has this name. An approved move would be refused."""
    target = Path(destination).expanduser().resolve()
    return openable_path(target).exists() and target != Path(current).resolve()


async def allowed_move_roots(db: AsyncSession, *, paused_too: bool = False) -> list[str]:
    """Folders a file may be moved into: watched folders and active project folders.

    A new suggestion goes only to a folder that is being watched. `paused_too` is for an answer
    being given: "Pause everything" must not turn a shown folder into a refused one. Then every
    watched folder counts, paused or not, whose marker is ours: one that came with a loaded
    database, or whose disk is not the same, may not exist here, and a move would create it.
    """
    if paused_too:
        roots = list((await db.scalars(select(WatchedRoot))).all())
        ours = await asyncio.to_thread(lambda: [_is_ours(root) for root in roots])
        active_roots = [root.root_path for root, mine in zip(roots, ours, strict=True) if mine]
        unknown = [Path(r.root_path) for r, mine in zip(roots, ours, strict=True) if not mine]
    else:
        watched = select(WatchedRoot.root_path).where(WatchedRoot.enabled.is_(True))
        active_roots = list((await db.scalars(watched)).all())
        unknown = []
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
    # A project made before project folders were checked may name a protected place.
    protected = await protected_places(db)
    # A watched folder that breaks the rule is paused for it, so it is left out here too.
    return [
        folder
        for folder in [*active_roots, *project_folders]
        if folder
        and not project_folder_refusal(folder, protected)
        and not any(Path(folder).is_relative_to(other) for other in unknown)
    ]


def _leads_elsewhere(destination: str) -> bool:
    """True if the folder that was shown, with links followed, is not the path that was shown.
    A suggested destination is written down with its links followed."""
    shown = Path(destination).parent
    return os.path.normcase(shown.resolve()) != os.path.normcase(shown)


def _is_ours(root: WatchedRoot) -> bool:
    """The rule the scan goes by. A folder just added gets its marker at its first scan."""
    state = check_marker(Path(root.root_path), str(root.id))
    new = root.enabled and root.last_reconciled_at is None
    return state == "ok" or (state == "missing" and new and Path(root.root_path).is_dir())


async def destination_refused(
    db: AsyncSession, proposal: ActionProposal, override: str | None
) -> bool:
    """True if this approval would put a file where files may not be moved, whether the folder
    was typed or suggested. Asked when the answer is given: folders change in between."""
    move = proposal.action_type == ProposalActionType.MOVE
    destination = override or (proposal.payload.get("destination_path") if move else None)
    if not destination:
        return False
    if not override and await asyncio.to_thread(_leads_elsewhere, destination):
        return True  # the folder shown is a link to another place now
    allowed = await allowed_move_roots(db, paused_too=True)
    return is_allowed_move_folder(str(Path(destination).parent), allowed) is None


async def file_fingerprint(asset: Asset) -> dict[str, Any]:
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


async def proposal_is_stale(proposal: ActionProposal, asset: Asset) -> bool:
    """True if the file is gone, changed, or was never fingerprinted (older proposals: ask again)."""
    expected = proposal.payload.get("file_sha256")
    if not expected:
        return True
    path = openable_path(asset.full_path)
    if not await asyncio.to_thread(path.is_file):
        return True
    return await asyncio.to_thread(compute_sha256, path) != expected


async def _link_it_will_add(
    db: AsyncSession, asset: Asset, payload: dict[str, Any]
) -> dict[str, str] | None:
    """The link approving this will make, unless the file has it already."""
    try:
        kind = LinkTargetType(payload["target_type"])
        target = uuid.UUID(payload["target_id"])
    except (KeyError, ValueError, TypeError):
        return None
    there = await db.scalar(
        select(AssetLink.id).where(
            AssetLink.asset_id == asset.id,
            AssetLink.target_type == kind,
            AssetLink.target_id == target,
        )
    )
    return None if there else {"target_type": kind.value, "target_id": str(target)}


async def _take(db: AsyncSession, proposal: ActionProposal, status: ProposalStatus) -> bool:
    """Take a waiting move or link for this answer. One statement, so only one answer can."""
    taken = await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.id == proposal.id,
            ActionProposal.status == ProposalStatus.PROPOSED,
        )
        .values(status=status, decided_at=datetime.now(UTC))
    )
    return bool(getattr(taken, "rowcount", 0))


async def release(db: AsyncSession, proposal_id: uuid.UUID) -> None:
    """After an unexpected error: finish the approval or ask again, as the next start would."""
    try:
        await db.rollback()
        await settle_claim(db, proposal_id)
    except Exception:
        logger.warning("Could not release approval %s", proposal_id, exc_info=True)


async def carry_out_decision(proposal_id: str | None, decision: dict[str, Any]) -> dict[str, Any]:
    """Apply the owner's answer to a proposal. `final_status` says what happened."""
    approved = bool(decision.get("approved", False))
    if not proposal_id:
        return {"final_status": "NO_PROPOSAL"}

    async with AsyncSessionLocal() as db:
        proposal = await db.get(ActionProposal, uuid.UUID(proposal_id))
        if not proposal:
            return {"final_status": "PROPOSAL_NOT_FOUND"}
        one_answer = proposal.action_type in ONE_ANSWER

        override = decision.get("override_destination")
        if approved and await destination_refused(db, proposal, override):
            # It must sit inside a watched or project folder. The proposal stays open.
            return {"final_status": "DESTINATION_REFUSED"}

        answer = ProposalStatus.APPROVED if approved else ProposalStatus.REJECTED
        if one_answer and not await _take(db, proposal, answer):
            return {"final_status": "ALREADY_DECIDED"}
        proposal.decided_at = datetime.now(UTC)
        if not approved:
            proposal.status = ProposalStatus.REJECTED
            await suggestions.answered(db, proposal, suggestions.REJECTED)
            await db.commit()
            return {"final_status": "REJECTED"}
        if not one_answer:
            return await carry_out_taken(db, proposal, override)

        await db.commit()  # taken: kept even if this process stops now
        try:
            return await carry_out_taken(db, proposal, override)
        except Exception:
            await release(db, uuid.UUID(proposal_id))
            raise


async def learn_from(proposal_id: uuid.UUID) -> None:
    """After a move the owner approved. It already happened, so failing to learn from it must
    not report it as failed."""
    try:
        async with AsyncSessionLocal() as db:
            if await is_on(db, "rules"):
                proposal = await db.get(ActionProposal, proposal_id)
                asset = await db.get(Asset, proposal.asset_id) if proposal else None
                if proposal and asset:
                    await links.learn_from_approval.get()(db, asset, proposal)
    except Exception:
        logger.warning("Could not learn from approved proposal %s", proposal_id, exc_info=True)


CHECKED_LATER = "The move will be checked at the next start."


async def _move_is_unchecked(db: AsyncSession, proposal_id: uuid.UUID) -> bool:
    """True while this approval's move is still written down as pending."""
    found = await db.scalar(
        select(AuditLog.id)
        .where(AuditLog.proposal_id == proposal_id, AuditLog.action_type == f"MOVE{PENDING}")
        .limit(1)
    )
    return found is not None


async def carry_out_taken(
    db: AsyncSession,
    proposal: ActionProposal,
    override: str | None = None,
    *,
    move_set: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Carry out an approval of a proposal **the caller has taken**. Only two callers take one:
    `carry_out_decision` above, and the answer to a list, which takes all its lines at once."""
    proposal_id = proposal.id
    asset = await db.get(Asset, proposal.asset_id)
    if not asset:
        proposal.status = ProposalStatus.FAILED
        await db.commit()
        return {"final_status": "FAILED"}

    # Renamed or moved since it was proposed: the old destination would undo that.
    renamed = (
        proposal.action_type == ProposalActionType.MOVE
        and proposal.payload.get("source_path", asset.full_path) != asset.full_path
    )
    if renamed or await proposal_is_stale(proposal, asset):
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
                link_added=await _link_it_will_add(db, asset, proposal.payload),
                expected_sha256=proposal.payload.get("file_sha256"),
                exact_name=True,
                move_set=move_set,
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
        if await _move_is_unchecked(db, proposal_id):
            # The file may have left its place. It stays taken, and the next start looks.
            return {"final_status": "MOVE_UNCHECKED", "move_error": f"{exc} {CHECKED_LATER}"}
        failed = await db.get(ActionProposal, proposal_id)
        if failed:
            failed.status = ProposalStatus.FAILED
            failed.decided_at = datetime.now(UTC)
            failed.payload = {**failed.payload, "failed_reason": str(exc)}
            await db.commit()
        return {"final_status": "MOVE_FAILED", "move_error": str(exc)}

    filing = proposal.action_type in ONE_ANSWER
    linked = filing and await make_the_link(db, asset, proposal.payload)
    if linked:
        await suggestions.answered(db, proposal, suggestions.APPROVED)
        if asset.status == AssetStatus.INBOX:
            asset.status = AssetStatus.LINKED
    proposal.status = ProposalStatus.EXECUTED
    await db.commit()
    return {"final_status": "EXECUTED"}
