from __future__ import annotations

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
from app.services.cost_guard import can_spend_cloud, record_usage
from app.services.llm_clients import DEEPSEEK_NO_THINKING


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
    if use_ai_summary and settings.deepseek_api_key and await can_spend_cloud(db):
        client = AsyncOpenAI(api_key=settings.deepseek_api_key, base_url=settings.deepseek_base_url)
        resp = await client.chat.completions.create(
            model=settings.deepseek_model,
            temperature=0.2,
            extra_body=DEEPSEEK_NO_THINKING,
            messages=[
                {
                    "role": "system",
                    "content": "Write a crisp 3-bullet executive recap and next-step checklist from these workspace stats.",
                },
                {"role": "user", "content": markdown},
            ],
        )
        ai_recap = resp.choices[0].message.content or None
        in_tok = resp.usage.prompt_tokens if resp.usage else 0
        out_tok = resp.usage.completion_tokens if resp.usage else 0
        await record_usage(
            db,
            provider="deepseek",
            model=settings.deepseek_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )

    return {"stats": stats, "markdown": markdown, "ai_recap": ai_recap}
