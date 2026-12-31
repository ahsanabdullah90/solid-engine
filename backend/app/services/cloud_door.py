"""The one place anything is sent to a cloud model.

Every send needs the privacy gate's answer, is checked once more, is held to the daily
spending limit and is written in the record of what left this PC. Without an answer that says
it may leave, nothing is sent.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator, Sequence
from typing import Any, Literal

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from app.config import CLAUDE_BASE_URL, is_https, settings
from app.db.session import AsyncSessionLocal
from app.services import sent_log
from app.services.cost_guard import (
    estimate_call_usd,
    estimate_cost_usd,
    reserve_cloud_call,
    settle_cloud_call,
)
from app.services.privacy import GateAnswer, any_must_stay, is_text_sensitive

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
        max_retries=0,  # one reservation and one row in the sent record cover one send
    )


def _deepseek_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
        max_retries=0,
    )


_slots: dict[str, asyncio.Semaphore] = {}


# Keys of our own JSON payloads that hold ids, not the user's words.
_ID_KEYS = {"id", "target_id"}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in _ID_KEYS:
                yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _words(text: str) -> Iterator[str]:
    """What a message says. JSON is read value by value: written out, it hides Urdu and new
    lines behind escapes."""
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict | list):
        yield from _strings(parsed)
    else:
        yield text


def _check(answer: GateAnswer | None, request: dict[str, Any]) -> None:
    """Refuse unless the gate said this may leave, and nothing in it reads as private.

    The system prompts are ours and are not read. Anything that is not text or a checked
    picture is refused.
    """
    if not isinstance(answer, GateAnswer) or answer.private is not False:
        raise CloudRefused("The privacy gate did not say this may leave this computer.")
    for message in request["messages"]:
        if message["role"] == "system":
            continue
        content = message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks:
            if block["type"] == "image":
                if answer.picture_checked is not True:
                    raise CloudRefused("This picture was not checked.")
            elif block["type"] != "text" or any(map(is_text_sensitive, _words(block["text"]))):
                raise CloudRefused("It reads as private.")


def _input_bytes(request: dict[str, Any]) -> int:
    """For the cost estimate. Urdu and other scripts take more tokens per letter than English,
    and more bytes too."""
    size = len((request.get("system") or "").encode(errors="replace"))
    for message in request["messages"]:
        content = message["content"]
        if isinstance(content, str):
            size += len(content.encode(errors="replace"))
            continue
        for block in content:
            text = block["type"] == "text"
            size += len(block["text"].encode(errors="replace")) if text else IMAGE_ESTIMATE_CHARS
    return size


def _size(request: dict[str, Any]) -> int:
    """About how many bytes the request is, as sent."""
    return len(json.dumps(request, ensure_ascii=False, default=str).encode())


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
    purpose: str,
    files: Sequence[str],
    about: Sequence[uuid.UUID],
    request: dict[str, Any],
) -> Any:
    """Send one request and return the provider's response.

    `purpose` and `files` (their names) go into the record of what left this PC.
    `about` is the id of every file whose words or name are in the request. The database is
    asked about them again here, so a caller that forgot the privacy rule is still stopped.
    `answer` is what the privacy gate said about this content. The user's words are found in
    the request itself and read once more. At most MAX_CONCURRENT_CLOUD_CALLS requests are in
    flight.
    """
    _check(answer, request)
    if provider == "deepseek" and not is_https(settings.deepseek_base_url):
        raise CloudRefused("DEEPSEEK_BASE_URL must start with https://, so nothing was sent.")
    model = request["model"]
    estimate = estimate_call_usd(provider, model, _input_bytes(request), request["max_tokens"])
    async with AsyncSessionLocal() as db:
        if files and not about:  # a forgotten id cannot pass
            raise CloudRefused("It is not known which file this is, so it was not sent.")
        if await any_must_stay(db, about):
            raise CloudRefused("A file of it must stay on this computer.")
        reservation = await reserve_cloud_call(
            db, provider=provider, model=model, estimated_usd=estimate
        )
        if reservation is None:
            raise OverDailyLimit("Today's cloud spending limit is reached.")
        if "cloud" not in _slots:
            _slots["cloud"] = asyncio.Semaphore(MAX_CONCURRENT_CLOUD_CALLS)
        record = None
        try:
            async with _slots["cloud"]:
                record = await sent_log.start(
                    service=provider, purpose=purpose, files=files, size=_size(request)
                )
                if provider == "claude":
                    response = await _claude_client().messages.create(**request)
                else:
                    response = await _deepseek_client().chat.completions.create(**request)
        except Exception:
            if record is not None:
                await sent_log.finish(record, "failed", cost_usd=estimate)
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
        cost = estimate_cost_usd(provider, input_tokens, output_tokens, model)
        await sent_log.finish(record, "sent", cost_usd=cost)
        await settle_cloud_call(
            db,
            reservation,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    return response
