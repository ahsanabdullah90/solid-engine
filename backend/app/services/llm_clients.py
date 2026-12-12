from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from app.config import settings
from app.db.models_incidents import IncidentSeverity
from app.services.incidents import circuit_breakers, record_incident

logger = logging.getLogger("solid_engine.llm")
LLM_REQUEST_TIMEOUT_SECONDS = 45.0

CLASSIFY_SYSTEM_PROMPT = (
    "You are Solid Engine, a strict personal data and project organizer. "
    "Given a file's metadata, text preview, and candidate Projects / Personal Categories, "
    "return ONLY valid JSON with keys: "
    "target_type ('PROJECT' or 'CATEGORY' or 'NONE'), target_id (UUID string or null), "
    "confidence (float 0.0-1.0), summary (1-2 sentences), tags (list of 2-5 short strings), "
    "suggested_move_folder (optional folder path or null), rationale (1 concise sentence)."
)


def _safe_parse_json(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return {
            "target_type": "NONE",
            "target_id": None,
            "confidence": 0.0,
            "summary": raw[:300],
            "tags": [],
            "suggested_move_folder": None,
            "rationale": "Failed to parse structured JSON response.",
        }


async def classify_with_deepseek(
    *,
    filename: str,
    full_path: str,
    preview: str,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any], int, int]:
    """Tier 2 bulk classifier using DeepSeek's OpenAI-compatible chat API."""
    circuit_breakers.check("deepseek")
    client = AsyncOpenAI(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    user_payload = {
        "filename": filename,
        "full_path": full_path,
        "preview": preview[:3500],
        "candidates": candidates,
    }
    try:
        resp = await client.chat.completions.create(
            model=settings.deepseek_model,
            response_format={"type": "json_object"},
            temperature=0.1,
            messages=[
                {"role": "system", "content": CLASSIFY_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_payload)},
            ],
        )
    except Exception as exc:
        if circuit_breakers.record_failure("deepseek"):
            await record_incident(
                service="langgraph",
                severity=IncidentSeverity.WARNING,
                error_code="LLM_CIRCUIT_OPEN",
                message=f"DeepSeek circuit breaker opened after repeated failures: {exc}",
                exc=exc,
                context={"provider": "deepseek", "filename": filename},
            )
        raise
    circuit_breakers.record_success("deepseek")
    text = resp.choices[0].message.content or "{}"
    in_tok = resp.usage.prompt_tokens if resp.usage else 0
    out_tok = resp.usage.completion_tokens if resp.usage else 0
    return _safe_parse_json(text), in_tok, out_tok


async def review_with_claude(
    *,
    filename: str,
    full_path: str,
    preview: str,
    candidates: list[dict[str, Any]],
    prior_result: dict[str, Any] | None = None,
    image_path: str | None = None,
) -> tuple[dict[str, Any], int, int]:
    """Tier 3 escalation & vision classifier using Anthropic Claude."""
    circuit_breakers.check("claude")
    client = AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    content_blocks: list[dict[str, Any]] = []

    if image_path and Path(image_path).exists():
        img_bytes = Path(image_path).read_bytes()
        ext = Path(image_path).suffix.lower().lstrip(".")
        media_map = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "webp": "image/webp",
        }
        media_type = media_map.get(ext, "image/png")
        content_blocks.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": base64.b64encode(img_bytes).decode("ascii"),
                },
            }
        )

    user_payload = {
        "filename": filename,
        "full_path": full_path,
        "preview": preview[:4000],
        "candidates": candidates,
        "first_pass_classification": prior_result,
    }
    content_blocks.append({"type": "text", "text": json.dumps(user_payload)})

    try:
        resp = await client.messages.create(
            model=settings.claude_model,
            max_tokens=600,
            temperature=0.1,
            system=CLASSIFY_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content_blocks}],
        )
    except Exception as exc:
        if circuit_breakers.record_failure("claude"):
            await record_incident(
                service="langgraph",
                severity=IncidentSeverity.WARNING,
                error_code="LLM_CIRCUIT_OPEN",
                message=f"Claude circuit breaker opened after repeated failures: {exc}",
                exc=exc,
                context={"provider": "claude", "filename": filename},
            )
        raise
    circuit_breakers.record_success("claude")
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    return _safe_parse_json(text), resp.usage.input_tokens, resp.usage.output_tokens


async def compare_near_duplicates_with_claude(
    *,
    file_a: dict[str, Any],
    file_b: dict[str, Any],
) -> tuple[dict[str, Any], int, int]:
    """Ask Claude to summarize key differences between two near-duplicate files."""
    circuit_breakers.check("claude")
    client = AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    prompt = (
        "Compare File A and File B (near-duplicates). Return ONLY valid JSON with keys: "
        "diff_summary (2 concise sentences describing what changed), "
        "recommended_keep ('A' or 'B'), and rationale (1 sentence)."
    )
    try:
        resp = await client.messages.create(
            model=settings.claude_model,
            max_tokens=400,
            temperature=0.1,
            system=prompt,
            messages=[
                {"role": "user", "content": json.dumps({"file_a": file_a, "file_b": file_b})}
            ],
        )
    except Exception as exc:
        if circuit_breakers.record_failure("claude"):
            await record_incident(
                service="langgraph",
                severity=IncidentSeverity.WARNING,
                error_code="LLM_CIRCUIT_OPEN",
                message=f"Claude circuit breaker opened after repeated diff failures: {exc}",
                exc=exc,
                context={"provider": "claude", "operation": "compare_near_duplicates"},
            )
        raise
    circuit_breakers.record_success("claude")
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    return _safe_parse_json(text), resp.usage.input_tokens, resp.usage.output_tokens
