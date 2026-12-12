from __future__ import annotations

import logging
from typing import Any

from app.config import settings
from app.db.models import LinkSource
from app.graph.state import FileProcessingState
from app.services.local_vlm_client import classify_locally_with_vlm
from app.workers.gpu_service import gpu_manager

logger = logging.getLogger("solid_engine.graph.local")


def heuristic_local_classify(state: FileProcessingState) -> dict[str, Any]:
    """Deterministic offline fallback when Ollama is not running."""
    haystack = (
        f"{state.get('full_path', '')} {state.get('filename', '')} {state.get('preview', '')[:1000]}"
    ).lower()
    best: dict[str, Any] = {
        "target_type": "NONE",
        "target_id": None,
        "confidence": 0.4,
        "summary": "Classified locally (privacy-protected fallback).",
        "tags": ["local-only"],
        "suggested_move_folder": None,
        "rationale": "Matched locally via path/keyword heuristic.",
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
                "confidence": min(0.9, 0.55 + hits * 0.12),
                "summary": f"Locally matched to {cand['name']}.",
                "tags": ["local-only", cand["name"].lower()],
                "suggested_move_folder": None,
                "rationale": f"Local privacy match ({hits} keyword/path hits).",
            }
    return best


async def local_vlm_classify_node(state: FileProcessingState) -> FileProcessingState:
    """Upgraded local_classify node: evicts heavy PyTorch models on 8GB RTX 3070 Ti,
    then runs a quantized local VLM (qwen2.5vl:7b via Ollama) with 100% offline privacy.
    """
    if not settings.enable_local_gpu:
        return {
            "classification": heuristic_local_classify(state),
            "classification_source": LinkSource.LOCAL_GPU.value,
        }

    image_path = state.get("full_path") if state.get("is_image") else None

    # Acquire exclusive GPU lock & evict Docling/Whisper so 8GB VRAM has ~5.5GB+ headroom
    async with gpu_manager._heavy_lock:
        gpu_manager._unload_heavy_models()
        vlm_result = await classify_locally_with_vlm(
            filename=state.get("filename", ""),
            full_path=state.get("full_path", ""),
            preview=state.get("preview", ""),
            candidates=state.get("candidates", []),
            image_path=image_path,
        )

    if vlm_result is not None:
        return {
            "classification": vlm_result,
            "classification_source": LinkSource.LOCAL_GPU.value,
        }

    return {
        "classification": heuristic_local_classify(state),
        "classification_source": LinkSource.LOCAL_GPU.value,
    }
