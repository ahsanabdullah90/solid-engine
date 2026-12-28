from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.cost_guard import get_daily_cap_usd, get_today_spend_usd

router = APIRouter(prefix="/api", tags=["langgraph-and-hitl"])


@router.get("/usage/today")
async def get_daily_usage(db: AsyncSession = Depends(get_db)) -> dict:
    spend = await get_today_spend_usd(db)
    cap = await get_daily_cap_usd(db)
    return {
        "today_spend_usd": spend,
        "daily_cap_usd": cap,
        "remaining_usd": max(0.0, round(cap - spend, 6)),
    }
