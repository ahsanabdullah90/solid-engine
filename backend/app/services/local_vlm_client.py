from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger("solid_engine.local_vlm")

LOCAL_SYSTEM_PROMPT = (
    "You are Solid Engine's private local-only classifier running on the user's GPU. "
    "Classify this sensitive file into one of the provided Projects or Personal Categories. "
    "Return ONLY valid JSON with keys: "
    "target_type ('PROJECT' or 'CATEGORY' or 'NONE'), target_id (UUID string or null), "
    "confidence (float 0.0-1.0), summary (1-2 concise sentences), tags (list of 2-5 short strings), "
    "suggested_move_folder (optional folder path or null), rationale (1 concise sentence)."
)


def _safe_parse_json(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return {
        "target_type": "NONE",
        "target_id": None,
        "confidence": 0.0,
        "summary": raw[:280],
        "tags": ["local-vlm"],
        "suggested_move_folder": None,
        "rationale": "Could not parse structured JSON from local VLM.",
    }


def build_ollama_payload(
    *,
    filename: str,
    full_path: str,
    preview: str,
    candidates: list[dict[str, Any]],
    image_path: str | None = None,
    model: str | None = None,
    keep_alive: str | None = None,
) -> dict[str, Any]:
    """Build an Ollama /api/chat payload with optional base64 image and 90s auto-unload."""
    resolved_model = model or settings.local_vlm_model
    resolved_keep_alive = keep_alive or settings.local_vlm_keep_alive
    user_content = json.dumps(
        {
            "filename": filename,
            "full_path": full_path,
            "preview": preview[:3000],
            "candidates": candidates,
        }
    )
    user_msg: dict[str, Any] = {"role": "user", "content": user_content}

    if image_path and Path(image_path).exists():
        img_bytes = Path(image_path).read_bytes()
        user_msg["images"] = [base64.b64encode(img_bytes).decode("ascii")]

    return {
        "model": resolved_model,
        "stream": False,
        "format": "json",
        "keep_alive": resolved_keep_alive,
        "options": {"temperature": 0.1, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": LOCAL_SYSTEM_PROMPT},
            user_msg,
        ],
    }


async def classify_locally_with_vlm(
    *,
    filename: str,
    full_path: str,
    preview: str,
    candidates: list[dict[str, Any]],
    image_path: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    keep_alive: str | None = None,
    timeout: float = 90.0,
) -> dict[str, Any] | None:
    """Run 100% local classification via Ollama; returns None if Ollama is unavailable."""
    resolved_base_url = base_url or settings.ollama_base_url
    payload = build_ollama_payload(
        filename=filename,
        full_path=full_path,
        preview=preview,
        candidates=candidates,
        image_path=image_path,
        model=model,
        keep_alive=keep_alive,
    )
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.post(f"{resolved_base_url.rstrip('/')}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            raw_text = (data.get("message") or {}).get("content", "")
            return _safe_parse_json(raw_text)
    except Exception as exc:
        logger.warning("Local VLM unavailable or failed (%s); falling back to heuristic.", exc)
        return None


COMPARE_SYSTEM_PROMPT = (
    "You compare two near-duplicate files for a private local file organizer. Return ONLY valid "
    "JSON with keys: diff_summary (2 concise sentences describing what changed), "
    "recommended_keep ('A' or 'B'), and rationale (1 sentence)."
)


async def compare_locally(
    *,
    file_a: dict[str, Any],
    file_b: dict[str, Any],
    model: str,
    base_url: str | None = None,
    timeout: float = 120.0,
) -> dict[str, Any] | None:
    """Compare two files' text with the local model (text only); None if Ollama is unavailable."""
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "keep_alive": settings.local_vlm_keep_alive,
        "options": {"temperature": 0.1, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": COMPARE_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"file_a": file_a, "file_b": file_b})},
        ],
    }
    url = f"{(base_url or settings.ollama_base_url).rstrip('/')}/api/chat"
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            raw_text = (resp.json().get("message") or {}).get("content", "")
        parsed = json.loads(raw_text.strip())
    except Exception as exc:
        logger.warning("Local comparison unavailable or failed (%s).", exc)
        return None
    return parsed if isinstance(parsed, dict) else None


async def extract_expiry_locally(
    *,
    system: str,
    payload: dict[str, Any],
    model: str,
    image_path: str | None = None,
    base_url: str | None = None,
    timeout: float = 120.0,
) -> dict[str, Any] | None:
    """Read an expiry date with the local model (image too when given); None if unavailable."""
    message: dict[str, Any] = {"role": "user", "content": json.dumps(payload)}
    if image_path and Path(image_path).is_file():
        message["images"] = [base64.b64encode(Path(image_path).read_bytes()).decode("ascii")]
    body = {
        "model": model,
        "stream": False,
        "format": "json",
        "keep_alive": settings.local_vlm_keep_alive,
        "options": {"temperature": 0.0, "num_ctx": 4096},
        "messages": [{"role": "system", "content": system}, message],
    }
    url = f"{(base_url or settings.ollama_base_url).rstrip('/')}/api/chat"
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.post(url, json=body)
            resp.raise_for_status()
            raw_text = (resp.json().get("message") or {}).get("content", "")
        parsed = json.loads(raw_text.strip())
    except Exception as exc:
        logger.warning("Local expiry reading unavailable or failed (%s).", exc)
        return None
    return parsed if isinstance(parsed, dict) else None
