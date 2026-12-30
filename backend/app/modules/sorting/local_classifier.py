from __future__ import annotations

import logging
from typing import Any

from app.answer import AI_DID_NOT_SORT_SUMMARY, NO_AI_SUMMARY, OLD_GUESS_SUMMARY
from app.config import settings
from app.db.models import LinkSource
from app.db.session import AsyncSessionLocal
from app.modules.sorting.classification import normalize_classification
from app.modules.sorting.state import FileProcessingState
from app.services import local_ai, workload
from app.services.local_vlm_client import classify_locally_with_vlm
from app.workers.gpu_service import gpu_manager

logger = logging.getLogger("solid_engine.graph.local")

GUESS_MAX_CONFIDENCE = 0.80  # a name-based guess never reaches the auto-link threshold
LOCAL_TEXT_KEEP_ALIVE = "5m"
LOCAL_TEXT_TIMEOUT_SECONDS = 120.0


def _nothing_matched(state: FileProcessingState) -> str:
    """What a file says that no AI sorted and no name matched."""
    if state.get("is_sensitive", True):
        return OLD_GUESS_SUMMARY  # a private file keeps its own words
    if settings.enable_local_gpu or settings.deepseek_api_key or settings.anthropic_api_key:
        return AI_DID_NOT_SORT_SUMMARY
    return NO_AI_SUMMARY


def heuristic_local_classify(state: FileProcessingState) -> dict[str, Any]:
    """Quick guess from the path, name and keywords. Works with nothing installed."""
    haystack = (
        f"{state.get('full_path', '')} {state.get('filename', '')} {state.get('preview', '')[:1000]}"
    ).lower()
    best: dict[str, Any] = {
        "target_type": "NONE",
        "target_id": None,
        "confidence": 0.4,
        "summary": _nothing_matched(state),
        "tags": ["local-only"],
        "suggested_move_folder": None,
        "rationale": "Looked at by name and folder only, without AI.",
    }
    best_hits = 0

    for cand in state.get("candidates", []):
        terms = [cand["name"].lower()] + [k.lower() for k in cand.get("keywords", [])]
        folder = (cand.get("canonical_folder") or "").lower()
        hits = sum(1 for t in terms if t and t in haystack)
        if folder and state.get("full_path", "").lower().startswith(folder):
            hits += 3
        if hits > best_hits:
            best_hits = hits
            best = {
                "target_type": cand["target_type"],
                "target_id": cand["target_id"],
                "confidence": min(GUESS_MAX_CONFIDENCE, 0.55 + hits * 0.12),
                "summary": f"Locally matched to {cand['name']}.",
                "tags": ["local-only", cand["name"].lower()],
                "suggested_move_folder": None,
                "rationale": f"Its name or folder matches ({hits} words). No AI was used.",
            }
    return best


def _guess(state: FileProcessingState) -> FileProcessingState:
    return {
        "classification": heuristic_local_classify(state),
        "classification_source": LinkSource.LOCAL_GPU.value,
        "sort_method": "guess",
    }


async def _blocked_by_guard() -> bool:
    """True when the workload guard says the computer is busy (battery, user active, schedule)."""
    try:
        async with AsyncSessionLocal() as db:
            return await workload.check_guard(db) is not None
    except Exception as exc:
        logger.debug("Workload guard unavailable (%s); continuing.", exc)
        return False


async def local_vlm_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Local AI sort (Ollama), or a quick guess when local AI is off, missing, or the PC is busy.

    The vision model (qwen2.5vl:7b) runs only on an NVIDIA card with about 8 GB; every other
    computer uses the small text model. A local AI answer is only ever a suggestion.
    """
    if not settings.enable_local_gpu:
        return _guess(state)

    model = await local_ai.current_model()
    if not await local_ai.local_ai_ready(model):
        return _guess(state)  # no waiting on a 90 s timeout for every file
    if await _blocked_by_guard():
        return _guess(state)

    with_images = local_ai.supports_images(model)
    image_path = state.get("full_path") if state.get("is_image") and with_images else None
    candidates = state.get("candidates", [])

    async with workload.heavy_lock:
        if with_images:
            # Evict Docling/Whisper so 8 GB VRAM has headroom for the vision model.
            async with gpu_manager._heavy_lock:
                gpu_manager._unload_heavy_models()
                raw = await classify_locally_with_vlm(
                    filename=state.get("filename", ""),
                    full_path=state.get("full_path", ""),
                    preview=state.get("preview", ""),
                    candidates=candidates,
                    image_path=image_path,
                    model=model,
                )
        else:
            raw = await classify_locally_with_vlm(
                filename=state.get("filename", ""),
                full_path=state.get("full_path", ""),
                preview=state.get("preview", ""),
                candidates=candidates,
                model=model,
                keep_alive=LOCAL_TEXT_KEEP_ALIVE,
                timeout=LOCAL_TEXT_TIMEOUT_SECONDS,
            )

    if raw is None:
        return _guess(state)
    return {
        "classification": normalize_classification(raw, candidates),
        "classification_source": LinkSource.LOCAL_GPU.value,
        "sort_method": "local_ai",
    }
