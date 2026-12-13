from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiUsageLog

# Conservative USD per 1M tokens (input, output)
MODEL_RATES_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek": (0.28, 0.42),
    "claude": (3.00, 15.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def estimate_cost_usd(
    provider: str, input_tokens: int, output_tokens: int, model: str | None = None
) -> float:
    """Rate by model id when known, else by provider (unknown providers use the Claude rate)."""
    rates = MODEL_RATES_PER_1M.get((model or "").lower()) or MODEL_RATES_PER_1M.get(
        provider.lower(), (3.00, 15.00)
    )
    in_rate, out_rate = rates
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


async def get_daily_cap_usd(db: AsyncSession) -> float:
    """Spend cap from the user's runtime override, else `.env`."""
    from app.services.runtime_settings import get_runtime_value

    return float(await get_runtime_value(db, "daily_api_spend_cap_usd"))


async def can_spend_cloud(db: AsyncSession) -> bool:
    return (await get_today_spend_usd(db)) < await get_daily_cap_usd(db)


async def get_today_spend_by_provider(db: AsyncSession) -> list[dict[str, float | int | str]]:
    """Today's (UTC) cloud spend and call count grouped by provider."""
    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = (
        await db.execute(
            select(
                ApiUsageLog.provider,
                func.count(ApiUsageLog.id),
                func.coalesce(func.sum(ApiUsageLog.estimated_cost_usd), 0.0),
            )
            .where(ApiUsageLog.created_at >= start_of_day)
            .group_by(ApiUsageLog.provider)
        )
    ).all()
    return [
        {"provider": provider, "calls": int(calls), "cost_usd": round(float(cost), 6)}
        for provider, calls, cost in rows
    ]


async def record_usage(
    db: AsyncSession,
    *,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> ApiUsageLog:
    cost = estimate_cost_usd(provider, input_tokens, output_tokens, model)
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
