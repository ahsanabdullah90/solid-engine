from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import GroupComparison
from app.db.models import (
    Asset,
)
from app.db.session import get_db
from app.graph.workflow import run_file_workflow
from app.services.cost_guard import get_daily_cap_usd, get_today_spend_usd
from app.services.duplicate_compare import check_cloud_diff_privacy, compare_group  # noqa: F401

router = APIRouter(prefix="/api", tags=["langgraph-and-hitl"])


@router.post("/assets/{asset_id}/classify")
async def classify_asset_now(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Run the LangGraph classification workflow on demand for a single asset."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    # End this request's transaction first: on a new install the workflow creates its tables
    # with indexes built CONCURRENTLY, which waits for every open transaction, this one too.
    await db.commit()
    result = await run_file_workflow(str(asset_id))
    return {
        "asset_id": str(asset_id),
        "final_status": result.get("final_status"),
        "proposal_id": result.get("proposal_id"),
        "classification": result.get("classification"),
    }


@router.post(
    "/duplicates/{group_id}/diff",
    response_model=GroupComparison,
    response_model_exclude_unset=True,
)
async def generate_near_duplicate_diff(
    group_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    """Summarise what differs in a duplicate group; falls back level by level, never fails.

    saved -> Claude Haiku (normal files) -> local AI -> plain summary. Private files never
    leave this computer.
    """
    result = await compare_group(db, group_id)
    if result is None:
        raise HTTPException(
            status_code=404, detail="Duplicate group with at least 2 members not found."
        )
    return result


@router.get("/usage/today")
async def get_daily_usage(db: AsyncSession = Depends(get_db)) -> dict:
    spend = await get_today_spend_usd(db)
    cap = await get_daily_cap_usd(db)
    return {
        "today_spend_usd": spend,
        "daily_cap_usd": cap,
        "remaining_usd": max(0.0, round(cap - spend, 6)),
    }
