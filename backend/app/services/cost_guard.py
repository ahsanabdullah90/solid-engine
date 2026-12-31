from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiUsageLog

# USD per 1M tokens (input, output), by model id. Never by provider: a dearer model of the same
# provider would be counted too low.
MODEL_RATES_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek-flash": (0.30, 1.20),  # peak hours; off-peak is half
    "claude-haiku-5-5": (0.10, 0.50),
}
# Some models cost more for a long prompt: (input tokens above which, the rates then).
LONG_PROMPT_RATES: dict[str, tuple[int, tuple[float, float]]] = {
    "claude-haiku-5-5": (100_000, (0.50, 2.50)),
}
# A model whose price is not known here is counted high, so that the daily limit stops early.
UNKNOWN_RATES = (10.00, 50.00)


def price_is_known(model: str | None) -> bool:
    return (model or "").lower() in MODEL_RATES_PER_1M


def estimate_cost_usd(
    provider: str, input_tokens: int, output_tokens: int, model: str | None = None
) -> float:
    name = (model or "").lower()
    in_rate, out_rate = MODEL_RATES_PER_1M.get(name, UNKNOWN_RATES)
    if name in LONG_PROMPT_RATES and input_tokens > LONG_PROMPT_RATES[name][0]:
        in_rate, out_rate = LONG_PROMPT_RATES[name][1]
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
    provider: str, model: str | None, input_bytes: int, max_output_tokens: int
) -> float:
    """Rough cost before a call: about 4 bytes per input token, plus the output limit."""
    return estimate_cost_usd(provider, max(1, input_bytes // 4), max_output_tokens, model)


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
