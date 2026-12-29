"""Search vectors ("embeddings") with the best model this computer can run.

NVIDIA card with the GPU add-on: BGE-M3 on the graphics card. Otherwise, once the user
installed it with the System Check page's Install button: Multilingual E5 small (int8 ONNX,
about 135 MB) on the processor. Neither: no vectors, and search uses keywords only.

Vectors from different models cannot be compared, so every stored vector records its model
(``embedding_model``) and every search compares only vectors of the active model. When the
model changes (new computer, add-on installed), ``refresh_search_index_job`` rebuilds the old
vectors in the background. Small-model vectors (384 numbers) are padded with zeros to the
column's 1024: cosine similarity is unchanged by the padding.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import threading
import time
from typing import Any

from app.config import models_hub_dir, settings
from app.services import model_store

logger = logging.getLogger("solid_engine.embeddings")

DIM = 1024
GPU_MODEL = "BAAI/bge-m3"
SMALL_MODEL = "intfloat/multilingual-e5-small"  # recorded in embedding_model columns
SMALL_REPO = "Xenova/multilingual-e5-small"  # the same model converted to int8 ONNX
SMALL_FILES = [
    "onnx/model_quantized.onnx",
    "tokenizer.json",
    "config.json",
    "special_tokens_map.json",
    "tokenizer_config.json",
]
SMALL_MB = 135
# The `search` extra in pyproject.toml (already present when transcription is installed).
RUNTIME_PACKAGES = [
    "onnxruntime>=1.17,!=1.24.0,!=1.24.1",
    "tokenizers>=0.15",
    "huggingface-hub>=0.21",
]
RUNTIME_MB = 25
MAX_TOKENS = 512
# Near-duplicate text: cosine similarity at or above which two files count as near copies.
# E5 scores unrelated text higher than BGE-M3 does, so it needs a stricter line.
NEAR_DUPLICATE_SIMILARITY = {GPU_MODEL: 0.94, SMALL_MODEL: 0.97}

_active: dict[str, Any] = {}  # "at": monotonic time, "model": last answer


def quiet_onnxruntime() -> None:
    """Call before a model is loaded: the second lock on usage reports (app/config.py is the first).

    A library that is missing or refuses changes nothing.
    """
    try:
        import onnxruntime

        onnxruntime.disable_telemetry_events()
    except ImportError:
        return  # not installed: there is nothing to quiet
    except Exception as exc:
        logger.warning("onnxruntime did not take the switch for usage reports: %s", exc)


def runtime_ready() -> bool:
    importlib.invalidate_caches()  # the add-on may have been installed while the app runs
    return all(
        importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers", "huggingface_hub")
    )


def small_model_ready() -> bool:
    """The processor model's files are on this computer (no download needed)."""
    if not runtime_ready():
        return False
    from huggingface_hub import try_to_load_from_cache

    return all(
        isinstance(try_to_load_from_cache(SMALL_REPO, name, cache_dir=models_hub_dir()), str)
        for name in SMALL_FILES
    )


def download_small_model() -> None:
    """Download the processor model into the app's models folder (Install button only)."""
    from huggingface_hub import snapshot_download

    snapshot_download(SMALL_REPO, allow_patterns=SMALL_FILES, cache_dir=models_hub_dir())


def _gpu_embedder_installed() -> bool:
    importlib.invalidate_caches()
    return importlib.util.find_spec("sentence_transformers") is not None


def _cuda_ready() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _choose() -> str | None:
    if not settings.enable_local_gpu:
        return None
    gpu_installed = _gpu_embedder_installed() and model_store.search_ready()
    if gpu_installed and _cuda_ready():
        return GPU_MODEL
    if small_model_ready():
        return SMALL_MODEL
    # The GPU add-on without a usable card still works on the processor, only slowly.
    return GPU_MODEL if gpu_installed else None


def active_model(refresh: bool = False) -> str | None:
    """The model used for new vectors and searches now (checked again every minute)."""
    if refresh or time.monotonic() - _active.get("at", -1e9) > 60:
        _active.update(at=time.monotonic(), model=_choose())
    return _active["model"]


def pad(vector: list[float]) -> list[float]:
    return vector + [0.0] * (DIM - len(vector))


class SmallEmbedder:
    """Multilingual E5 small on the processor: tokenize, ONNX, mean-pool, normalize."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._tokenizer: Any = None

    def _load(self) -> None:
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        from tokenizers import Tokenizer

        folder = snapshot_download(
            SMALL_REPO,
            allow_patterns=SMALL_FILES,
            cache_dir=models_hub_dir(),
            local_files_only=True,
        )
        quiet_onnxruntime()
        options = ort.SessionOptions()
        # Half the processor: the computer stays usable while files are indexed.
        options.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        self._session = ort.InferenceSession(
            os.path.join(folder, "onnx", "model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        tokenizer = Tokenizer.from_file(os.path.join(folder, "tokenizer.json"))
        tokenizer.enable_truncation(max_length=MAX_TOKENS)
        tokenizer.enable_padding()
        self._tokenizer = tokenizer
        logger.info("Loaded search model %s on the processor", SMALL_MODEL)

    def embed(self, texts: list[str], *, query: bool) -> list[list[float]]:
        import numpy as np

        with self._lock:
            if self._session is None:
                self._load()
        prefix = "query: " if query else "passage: "  # how E5 was trained
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 8):
            batch = self._tokenizer.encode_batch([prefix + t for t in texts[start : start + 8]])
            ids = np.array([e.ids for e in batch], dtype=np.int64)
            mask = np.array([e.attention_mask for e in batch], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in {i.name for i in self._session.get_inputs()}:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = self._session.run(None, feed)[0]
            summed = (hidden * mask[..., None]).sum(axis=1)
            mean = summed / np.clip(mask.sum(axis=1, keepdims=True), 1, None)
            mean /= np.clip(np.linalg.norm(mean, axis=1, keepdims=True), 1e-12, None)
            vectors.extend(pad(v.tolist()) for v in mean)
        return vectors


small_embedder = SmallEmbedder()


async def embed(
    texts: list[str], *, query: bool = False, priority: str = "background"
) -> tuple[str | None, list[list[float]]]:
    """(model used, one 1024-number vector per text). ``(None, [])`` when no model is available.

    ``query`` marks a search question rather than file text (the small model treats them
    differently). Failures fall back to no vectors, so indexing and keyword search go on.
    """
    import asyncio

    model = await asyncio.to_thread(active_model)
    if not texts or model is None:
        return None, []
    try:
        if model == SMALL_MODEL:
            return model, await asyncio.to_thread(small_embedder.embed, texts, query=query)
        from app.workers.gpu_service import gpu_manager

        vectors = await gpu_manager.embed_texts(texts, priority=priority)
        return (model, vectors) if vectors else (None, [])
    except Exception as exc:
        logger.warning("Search vectors failed (%s); using keywords only.", exc)
        return None, []
