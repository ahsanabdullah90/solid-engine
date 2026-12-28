from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from openai import AsyncOpenAI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    LinkTargetType,
    Project,
    ProjectStatus,
)
from app.services.cost_guard import estimate_call_usd, reserve_cloud_call, settle_cloud_call
from app.services.incidents import circuit_breakers
from app.services.llm_clients import DEEPSEEK_NO_THINKING, LLM_REQUEST_TIMEOUT_SECONDS
from app.services.privacy import private_targets

logger = logging.getLogger("solid_engine.timeline")

RECAP_MAX_TOKENS = 600
RECAP_SYSTEM_PROMPT = (
    "Write a crisp 3-bullet executive recap and next-step checklist from these workspace stats."
)


def sort_timeline_events(events: list[dict[str, Any]], *, limit: int = 50) -> list[dict[str, Any]]:
    """Sort heterogeneous timeline events newest-first by ISO timestamp."""
    return sorted(events, key=lambda e: e.get("timestamp") or "", reverse=True)[:limit]


def render_weekly_digest_markdown(stats: dict[str, Any]) -> str:
    """Build a crisp deterministic weekly Markdown digest at zero API cost."""
    lines = [
        f"# Solid Engine Weekly Digest (Last {stats['days']} Days)",
        "",
        f"- **New files indexed:** {stats['new_assets']}",
        f"- **Files linked to Projects/Personal:** {stats['new_links']}",
        f"- **Duplicates quarantined:** {stats['quarantined_count']}",
        f"- **Missing-file alerts:** {stats['missing_count']}",
        "",
        "## Most Active Projects",
    ]
    if stats["active_projects"]:
        for p in stats["active_projects"]:
            lines.append(f"- **{p['name']}**: {p['recent_files']} file(s) touched")
    else:
        lines.append("- No project file activity recorded in this window.")
    return "\n".join(lines)


async def get_project_timeline(
    db: AsyncSession,
    project_id: uuid.UUID,
    *,
    days: int = 30,
    limit: int = 50,
) -> dict[str, Any] | None:
    """Compile a chronological activity feed for a specific Project."""
    project = await db.get(Project, project_id)
    if not project:
        return None

    cutoff = datetime.now(UTC) - timedelta(days=days)
    linked_ids = list(
        (
            await db.scalars(
                select(AssetLink.asset_id).where(
                    AssetLink.target_type == LinkTargetType.PROJECT,
                    AssetLink.target_id == project_id,
                )
            )
        ).all()
    )

    events: list[dict[str, Any]] = []
    if linked_ids:
        assets = list(
            (
                await db.scalars(
                    select(Asset).where(Asset.id.in_(linked_ids), Asset.updated_at >= cutoff)
                )
            ).all()
        )
        asset_id_strs = {str(a.id) for a in assets}

        for a in assets:
            ev_type = "FILE_MISSING" if a.status == AssetStatus.MISSING else "FILE_ACTIVITY"
            ts = (
                a.missing_since
                if a.status == AssetStatus.MISSING and a.missing_since
                else (a.file_modified_at or a.updated_at)
            )
            events.append(
                {
                    "timestamp": ts.isoformat(),
                    "event_type": ev_type,
                    "title": f"{a.filename} ({a.status.value})",
                    "detail": a.summary or a.full_path,
                    "asset_id": str(a.id),
                }
            )

        proposals = list(
            (
                await db.scalars(
                    select(ActionProposal).where(
                        ActionProposal.asset_id.in_(linked_ids),
                        ActionProposal.created_at >= cutoff,
                    )
                )
            ).all()
        )
        for prop in proposals:
            events.append(
                {
                    "timestamp": prop.created_at.isoformat(),
                    "event_type": f"PROPOSAL_{prop.status.value}",
                    "title": f"{prop.action_type.value} proposal ({prop.status.value})",
                    "detail": prop.reason or "",
                    "asset_id": str(prop.asset_id),
                }
            )

        recent_logs = list(
            (
                await db.scalars(
                    select(AuditLog)
                    .where(AuditLog.created_at >= cutoff)
                    .order_by(AuditLog.created_at.desc())
                    .limit(200)
                )
            ).all()
        )
        for log in recent_logs:
            aid = str((log.details or {}).get("asset_id") or "")
            if aid in asset_id_strs:
                events.append(
                    {
                        "timestamp": log.created_at.isoformat(),
                        "event_type": log.action_type,
                        "title": f"{log.action_type}: {log.source_path or ''}",
                        "detail": f"-> {log.dest_path}" if log.dest_path else "",
                        "asset_id": aid,
                    }
                )

    sorted_events = sort_timeline_events(events, limit=limit)
    return {
        "project_id": str(project.id),
        "project_name": project.name,
        "days": days,
        "total_linked_files": len(linked_ids),
        "events": sorted_events,
    }


async def generate_weekly_digest(
    db: AsyncSession,
    *,
    days: int = 7,
    use_ai_summary: bool = False,
) -> dict[str, Any]:
    """Generate a 7-day workspace digest with optional DeepSeek executive commentary."""
    cutoff = datetime.now(UTC) - timedelta(days=days)

    new_assets = int(
        await db.scalar(select(func.count(Asset.id)).where(Asset.created_at >= cutoff)) or 0
    )
    new_links = int(
        await db.scalar(select(func.count(AssetLink.id)).where(AssetLink.created_at >= cutoff)) or 0
    )
    quarantined_count = int(
        await db.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.action_type == "QUARANTINE", AuditLog.created_at >= cutoff
            )
        )
        or 0
    )
    missing_count = int(
        await db.scalar(select(func.count(Asset.id)).where(Asset.status == AssetStatus.MISSING))
        or 0
    )

    proj_rows = (
        await db.execute(
            select(Project.id, Project.name, func.count(Asset.id).label("recent_files"))
            .join(
                AssetLink,
                (AssetLink.target_id == Project.id)
                & (AssetLink.target_type == LinkTargetType.PROJECT),
            )
            .join(Asset, Asset.id == AssetLink.asset_id)
            .where(Project.status == ProjectStatus.ACTIVE, Asset.updated_at >= cutoff)
            .group_by(Project.id, Project.name)
            .order_by(func.count(Asset.id).desc())
            .limit(10)
        )
    ).all()

    stats = {
        "days": days,
        "new_assets": new_assets,
        "new_links": new_links,
        "quarantined_count": quarantined_count,
        "missing_count": missing_count,
        "active_projects": [
            {"id": str(r.id), "name": r.name, "recent_files": int(r.recent_files)}
            for r in proj_rows
        ],
    }
    markdown = render_weekly_digest_markdown(stats)

    ai_recap: str | None = None
    if use_ai_summary and settings.deepseek_api_key:
        ai_recap = await _ai_recap(db, await _markdown_for_cloud(db, stats))

    return {"stats": stats, "markdown": markdown, "ai_recap": ai_recap}


async def _markdown_for_cloud(db: AsyncSession, stats: dict[str, Any]) -> str:
    """The digest as it may be sent: a private project is not named. The screen keeps the names."""
    private = await private_targets(db)
    projects = [
        {**p, "name": "a private project"} if uuid.UUID(p["id"]) in private else p
        for p in stats["active_projects"]
    ]
    return render_weekly_digest_markdown({**stats, "active_projects": projects})


async def _ai_recap(db: AsyncSession, markdown: str) -> str | None:
    """DeepSeek's short recap, inside the daily spending limit; None when it cannot be had."""
    if circuit_breakers.is_open("deepseek"):
        return None
    model = settings.deepseek_model
    reservation = await reserve_cloud_call(
        db,
        provider="deepseek",
        model=model,
        estimated_usd=estimate_call_usd(
            "deepseek", model, len(RECAP_SYSTEM_PROMPT) + len(markdown), RECAP_MAX_TOKENS
        ),
    )
    if reservation is None:
        return None
    recap: str | None = None
    in_tok = out_tok = 0
    failed = False
    try:
        client = AsyncOpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            timeout=LLM_REQUEST_TIMEOUT_SECONDS,
        )
        resp = await client.chat.completions.create(
            model=model,
            temperature=0.2,
            max_tokens=RECAP_MAX_TOKENS,
            extra_body=DEEPSEEK_NO_THINKING,
            messages=[
                {"role": "system", "content": RECAP_SYSTEM_PROMPT},
                {"role": "user", "content": markdown},
            ],
        )
        recap = resp.choices[0].message.content or None
        in_tok = resp.usage.prompt_tokens if resp.usage else 0
        out_tok = resp.usage.completion_tokens if resp.usage else 0
        circuit_breakers.record_success("deepseek")
    except Exception as exc:
        circuit_breakers.record_failure("deepseek")
        logger.warning("The AI recap failed; showing the digest without it: %s", exc)
        failed = True
    await settle_cloud_call(
        db,
        reservation,
        provider="deepseek",
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        failed=failed,
    )
    return recap
