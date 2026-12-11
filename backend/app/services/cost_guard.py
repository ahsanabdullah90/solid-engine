from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import ApiUsageLog

# Conservative USD per 1M tokens (input, output)
MODEL_RATES_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek": (0.28, 0.42),
    "claude": (3.00, 15.00),
}


def estimate_cost_usd(provider: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_RATES_PER_1M.get(provider.lower(), (3.00, 15.00))
    cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
    return round(cost, 6)


async def get_today_spend_usd(db: AsyncSession) -> float:
    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    total = await db.scalar(
        select(func.coalesce(func.sum(ApiUsageLog.estimated_cost_usd), 0.0)).where(
            ApiUsageLog.created_at >= start_of_day
        )
    )
    return round(float(total or 0.0), 6)


async def can_spend_cloud(db: AsyncSession) -> bool:
    return (await get_today_spend_usd(db)) < settings.daily_api_spend_cap_usd


async def record_usage(
    db: AsyncSession,
    *,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> ApiUsageLog:
    cost = estimate_cost_usd(provider, input_tokens, output_tokens)
    entry = ApiUsageLog(
        provider=provider,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_usd=cost,
    )
    db.add(entry)
    await db.commit()
    return entry
