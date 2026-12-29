"""The one place anything is sent to a cloud model.

Every send needs the privacy gate's answer, is checked once more, and is held to the daily
spending limit. Without an answer that says it may leave, nothing is sent. The record of what
left this PC belongs here too.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any, Literal

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from app.config import CLAUDE_BASE_URL, settings
from app.db.session import AsyncSessionLocal
from app.services.cost_guard import estimate_call_usd, reserve_cloud_call, settle_cloud_call
from app.services.privacy import GateAnswer, is_text_sensitive

Provider = Literal["claude", "deepseek"]

LLM_REQUEST_TIMEOUT_SECONDS = 45.0
MAX_CONCURRENT_CLOUD_CALLS = 2
# About 3,300 input tokens, the most one shrunk image costs: used to estimate a call's price.
IMAGE_ESTIMATE_CHARS = 13_000


class CloudRefused(Exception):
    """Nothing was sent."""


class OverDailyLimit(CloudRefused):
    """Nothing was sent: the call would pass today's spending limit."""


def _claude_client() -> AsyncAnthropic:
    return AsyncAnthropic(
        api_key=settings.anthropic_api_key or "",  # none would mean: find a login on this PC
        base_url=CLAUDE_BASE_URL,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )


def _deepseek_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )


_slots: dict[str, asyncio.Semaphore] = {}


def _check(answer: GateAnswer | None, texts: Sequence[str]) -> None:
    if not isinstance(answer, GateAnswer) or answer.private is not False:
        raise CloudRefused("The privacy gate did not say this may leave this computer.")
    if any(is_text_sensitive(text) for text in texts):
        raise CloudRefused("It reads as private.")


def _input_chars(request: dict[str, Any]) -> int:
    chars = len(request.get("system") or "")
    for message in request["messages"]:
        content = message["content"]
        if isinstance(content, str):
            chars += len(content)
            continue
        for block in content:
            chars += len(block["text"]) if block["type"] == "text" else IMAGE_ESTIMATE_CHARS
    return chars


def _tokens_used(provider: Provider, response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0
    if provider == "claude":
        return usage.input_tokens, usage.output_tokens
    return usage.prompt_tokens, usage.completion_tokens


async def send(
    provider: Provider,
    *,
    answer: GateAnswer | None,
    texts: Sequence[str],
    request: dict[str, Any],
) -> Any:
    """Send one request and return the provider's response.

    `answer` is what the privacy gate said about this content, and `texts` is every piece of the
    user's own words in the request (names, file text, the question), as written, so that they
    are read once more here. At most MAX_CONCURRENT_CLOUD_CALLS requests are in flight.
    """
    _check(answer, texts)
    model = request["model"]
    estimate = estimate_call_usd(provider, model, _input_chars(request), request["max_tokens"])
    async with AsyncSessionLocal() as db:
        reservation = await reserve_cloud_call(
            db, provider=provider, model=model, estimated_usd=estimate
        )
        if reservation is None:
            raise OverDailyLimit("Today's cloud spending limit is reached.")
        if "cloud" not in _slots:
            _slots["cloud"] = asyncio.Semaphore(MAX_CONCURRENT_CLOUD_CALLS)
        try:
            async with _slots["cloud"]:
                if provider == "claude":
                    response = await _claude_client().messages.create(**request)
                else:
                    response = await _deepseek_client().chat.completions.create(**request)
        except Exception:
            # A failed call keeps its estimate: it may still be billed.
            await settle_cloud_call(
                db,
                reservation,
                provider=provider,
                model=model,
                input_tokens=0,
                output_tokens=0,
                failed=True,
            )
            raise
        input_tokens, output_tokens = _tokens_used(provider, response)
        await settle_cloud_call(
            db,
            reservation,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    return response
