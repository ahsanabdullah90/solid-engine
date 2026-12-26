from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiUsageLog

# Conservative USD per 1M tokens (input, output)
MODEL_RATES_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek": (0.30, 1.20),  # deepseek-flash at peak hours; off-peak is half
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


# One fixed key, so only one reservation is made at a time across every process.
SPEND_LOCK_KEY = 721103


def estimate_call_usd(
    provider: str, model: str | None, input_chars: int, max_output_tokens: int
) -> float:
    """Rough cost before a call: about 4 characters per input token, plus the output limit."""
    return estimate_cost_usd(provider, max(1, input_chars // 4), max_output_tokens, model)


async def reserve_cloud_call(
    db: AsyncSession, *, provider: str, model: str, estimated_usd: float
) -> uuid.UUID | None:
    """Reserve the estimated cost under one database lock; None if that would pass the cap.

    The row is written before the call, so two calls running at once cannot both slip under the cap.
    """
    from sqlalchemy import text

    cap = await get_daily_cap_usd(db)
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SPEND_LOCK_KEY})
    spent = await get_today_spend_usd(db)
    if spent + estimated_usd > cap:
        await db.rollback()  # also releases the lock
        return None
    entry = ApiUsageLog(
        provider=provider,
        model=model,
        input_tokens=0,
        output_tokens=0,
        estimated_cost_usd=estimated_usd,
        reserved=True,
    )
    db.add(entry)
    await db.commit()  # releases the lock
    return entry.id


async def settle_cloud_call(
    db: AsyncSession,
    reservation_id: uuid.UUID | None,
    *,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    failed: bool = False,
) -> None:
    """Replace the estimate with the real cost. A failed call keeps its estimate: it may still be billed."""
    entry = await db.get(ApiUsageLog, reservation_id) if reservation_id else None
    if entry is None:
        await record_usage(
            db,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        return
    if failed and input_tokens == 0 and output_tokens == 0:
        entry.reserved = False
    else:
        entry.input_tokens = input_tokens
        entry.output_tokens = output_tokens
        entry.estimated_cost_usd = estimate_cost_usd(provider, input_tokens, output_tokens, model)
        entry.reserved = False
    await db.commit()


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
