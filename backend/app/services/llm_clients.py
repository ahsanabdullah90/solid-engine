from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
from pathlib import Path
from typing import Any

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from app.config import CLAUDE_BASE_URL, settings
from app.db.models_incidents import IncidentSeverity
from app.services.incidents import circuit_breakers, record_incident
from app.services.privacy import cloud_filename

logger = logging.getLogger("solid_engine.llm")
LLM_REQUEST_TIMEOUT_SECONDS = 45.0
DEEPSEEK_MAX_TOKENS = 400
# DeepSeek thinks by default, which would use up the small answer limits (and ignores temperature).
DEEPSEEK_NO_THINKING: dict[str, Any] = {"thinking": {"type": "disabled"}}
CLAUDE_MAX_TOKENS = 1024
EXPIRY_MAX_TOKENS = 300
COMPARE_MAX_TOKENS = 400
# About 3,300 input tokens, the most one shrunk image costs: used to estimate a call's price.
IMAGE_ESTIMATE_CHARS = 13_000
MAX_IMAGE_EDGE = 1568  # longest side Claude reads at full detail

CLASSIFY_SYSTEM_PROMPT = (
    "You are Solid Engine, a strict personal data and project organizer. "
    "Given a file's metadata, text preview, and candidate Projects / Personal Categories, "
    "return ONLY valid JSON with keys: "
    "target_type ('PROJECT' or 'CATEGORY' or 'NONE'), target_id (UUID string or null), "
    "confidence (float 0.0-1.0), summary (1-2 sentences), tags (list of 2-5 short strings), "
    "suggested_move_folder (one candidate's canonical_folder value copied exactly, or null), "
    "rationale (1 concise sentence)."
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


def _without_folders(
    candidates: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Cloud copies of the candidates, plus what each folder stand-in means.

    A project's folder is a full path, so the cloud gets "FOLDER_1" and so on in its place.
    """
    folders: dict[str, str] = {}
    safe: list[dict[str, Any]] = []
    for candidate in candidates:
        copy = dict(candidate)
        folder = copy.pop("canonical_folder", None)
        if folder:
            stand_in = f"FOLDER_{len(folders) + 1}"
            folders[stand_in] = folder
            copy["canonical_folder"] = stand_in
        safe.append(copy)
    return safe, folders


def _public_only(candidates: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The candidates that may be named to a cloud model; None if every one is private.

    Callers leave private ones out already: this holds if one forgets.
    """
    public = [c for c in candidates if not c.get("private")]
    return public if public or not candidates else None


def _with_real_folder(result: Any, folders: dict[str, str]) -> Any:
    """Turn a suggested stand-in back into its folder; any other suggestion is dropped."""
    if isinstance(result, dict) and result.get("suggested_move_folder") is not None:
        result["suggested_move_folder"] = folders.get(str(result["suggested_move_folder"]))
    return result


MAX_CONCURRENT_CLOUD_CALLS = 2
_cloud_slots: dict[str, asyncio.Semaphore] = {}


def _limited(create: Any) -> Any:
    """At most MAX_CONCURRENT_CLOUD_CALLS cloud requests in flight per process, so the spend cap overshoots little."""

    async def run(**kwargs: Any) -> Any:
        if "slots" not in _cloud_slots:
            _cloud_slots["slots"] = asyncio.Semaphore(MAX_CONCURRENT_CLOUD_CALLS)
        async with _cloud_slots["slots"]:
            return await create(**kwargs)

    return run


async def classify_with_deepseek(
    *,
    filename: str,
    full_path: str,
    preview: str,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any], int, int]:
    """Tier 2 bulk classifier using DeepSeek's OpenAI-compatible chat API."""
    public = _public_only(candidates)
    if public is None:
        return {}, 0, 0
    circuit_breakers.check("deepseek")
    client = AsyncOpenAI(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    # Folder paths are never sent to the cloud, only the cleaned file name (privacy rule).
    safe_candidates, folders = _without_folders(public)
    user_payload = {
        "filename": cloud_filename(filename),
        "preview": preview[:3500],
        "candidates": safe_candidates,
    }
    try:
        resp = await _limited(client.chat.completions.create)(
            model=settings.deepseek_model,
            response_format={"type": "json_object"},
            temperature=0.1,
            max_tokens=DEEPSEEK_MAX_TOKENS,
            extra_body=DEEPSEEK_NO_THINKING,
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
    return _with_real_folder(_safe_parse_json(text), folders), in_tok, out_tok


def prepare_image_for_claude(path: str) -> tuple[str, str] | None:
    """(media_type, base64) of the image shrunk to <= 1568 px on its long side, or None."""
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.load()
            has_alpha = img.mode in ("RGBA", "LA") or "transparency" in img.info
            img.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
            pixels = img.convert("RGBA" if has_alpha else "RGB")
            # Only the pixels are sent. A copied `info` would carry comments, captions, XMP or
            # other text the file holds into what goes to the cloud.
            pixels.info = {}
            buf = io.BytesIO()
            if has_alpha:
                pixels.save(buf, format="PNG")
                media_type = "image/png"
            else:
                pixels.save(buf, format="JPEG", quality=85)
                media_type = "image/jpeg"
    except Exception as exc:
        logger.info("Image %s could not be prepared for Claude (%s); sending text only.", path, exc)
        return None
    return media_type, base64.b64encode(buf.getvalue()).decode("ascii")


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
    public = _public_only(candidates)
    if public is None:
        return {}, 0, 0
    private_ids = {str(c.get("target_id")) for c in candidates if c.get("private")}
    if prior_result and str(prior_result.get("target_id")) in private_ids:
        prior_result = None  # its summary and reason may name it too
    circuit_breakers.check("claude")
    client = AsyncAnthropic(
        api_key=settings.anthropic_api_key or "",  # none would mean: find a login on this PC
        base_url=CLAUDE_BASE_URL,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    content_blocks: list[dict[str, Any]] = []

    if image_path and Path(image_path).exists():
        prepared = await asyncio.to_thread(prepare_image_for_claude, image_path)
        if prepared is not None:
            content_blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": prepared[0], "data": prepared[1]},
                }
            )

    safe_candidates, folders = _without_folders(public)
    if prior_result and prior_result.get("suggested_move_folder"):
        stand_ins = {folder: stand_in for stand_in, folder in folders.items()}
        prior_result = {
            **prior_result,
            "suggested_move_folder": stand_ins.get(prior_result["suggested_move_folder"]),
        }
    user_payload = {
        "filename": cloud_filename(filename),
        "preview": preview[:4000],
        "candidates": safe_candidates,
        "first_pass_classification": prior_result,
    }
    content_blocks.append({"type": "text", "text": json.dumps(user_payload)})

    try:
        resp = await _limited(client.messages.create)(
            model=settings.claude_model,
            max_tokens=CLAUDE_MAX_TOKENS,
            output_config={"effort": "low"},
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
    if getattr(resp, "stop_reason", None) == "refusal":
        logger.info("Claude declined to classify %s.", filename)
        return {}, resp.usage.input_tokens, resp.usage.output_tokens
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    result = _with_real_folder(_safe_parse_json(text), folders)
    return result, resp.usage.input_tokens, resp.usage.output_tokens


async def extract_expiry_with_claude(
    *,
    system: str,
    payload: dict[str, Any],
    image_path: str | None = None,
) -> tuple[dict[str, Any], int, int]:
    """Ask Claude for a document's expiry date as JSON ({} on a refusal; caller uses next level)."""
    circuit_breakers.check("claude")
    client = AsyncAnthropic(
        api_key=settings.anthropic_api_key or "",  # none would mean: find a login on this PC
        base_url=CLAUDE_BASE_URL,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    blocks: list[dict[str, Any]] = []
    if image_path and Path(image_path).exists():
        prepared = await asyncio.to_thread(prepare_image_for_claude, image_path)
        if prepared is not None:
            blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": prepared[0], "data": prepared[1]},
                }
            )
    blocks.append({"type": "text", "text": json.dumps(payload)})
    try:
        resp = await _limited(client.messages.create)(
            model=settings.claude_model,
            max_tokens=EXPIRY_MAX_TOKENS,
            output_config={"effort": "low"},
            system=system,
            messages=[{"role": "user", "content": blocks}],
        )
    except Exception as exc:
        if circuit_breakers.record_failure("claude"):
            await record_incident(
                service="langgraph",
                severity=IncidentSeverity.WARNING,
                error_code="LLM_CIRCUIT_OPEN",
                message=f"Claude circuit breaker opened after repeated expiry failures: {exc}",
                exc=exc,
                context={"provider": "claude", "operation": "extract_expiry"},
            )
        raise
    circuit_breakers.record_success("claude")
    if getattr(resp, "stop_reason", None) == "refusal":
        return {}, resp.usage.input_tokens, resp.usage.output_tokens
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
        api_key=settings.anthropic_api_key or "",  # none would mean: find a login on this PC
        base_url=CLAUDE_BASE_URL,
        timeout=LLM_REQUEST_TIMEOUT_SECONDS,
    )
    prompt = (
        "Compare File A and File B (near-duplicates). Return ONLY valid JSON with keys: "
        "diff_summary (2 concise sentences describing what changed), "
        "recommended_keep ('A' or 'B'), and rationale (1 sentence)."
    )
    try:
        resp = await _limited(client.messages.create)(
            model=settings.claude_model,
            max_tokens=COMPARE_MAX_TOKENS,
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
    if getattr(resp, "stop_reason", None) == "refusal":
        return {}, resp.usage.input_tokens, resp.usage.output_tokens  # caller uses the next level
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    return _safe_parse_json(text), resp.usage.input_tokens, resp.usage.output_tokens
