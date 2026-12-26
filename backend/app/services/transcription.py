"""Transcribing speech in audio and video with the best model this computer can run.

NVIDIA card: the "medium" model, whole file. Processor only: "small" (8 GB+ memory) or
"base", and only the first 30 minutes so a long video cannot keep the computer busy for hours.
A model is used only after the user downloaded it with the System Check page's Install
button: nothing is fetched on the fly. Speech never leaves this computer.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import logging
import shutil
from functools import lru_cache
from pathlib import Path

from app.config import models_hub_dir, settings
from app.services.hashing import openable_path
from app.services.ocr import SOURCE_NO_TEXT, OcrOutcome

logger = logging.getLogger("solid_engine.transcription")

SOURCE_WHISPER = "whisper"
SOURCE_WAITING = "waiting_transcript"  # transcribed once the add-on and model exist
SOURCE_FAILED = "transcript_failed"  # not retried automatically

# The `transcription` extra in pyproject.toml. PyAV 19 removed an argument faster-whisper uses.
PACKAGES = ["faster-whisper>=1.1.0", "av>=11,<19"]
PACKAGE_MB = 80  # faster-whisper and what it needs, Windows wheels for Python 3.12
MODEL_MB = {"base": 148, "small": 486, "medium": 1531}  # Systran/faster-whisper-* files
MODEL_FILES = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
MAX_SECONDS_ON_PROCESSOR = 30 * 60


def choose_model(nvidia: bool, ram_gb: float) -> str:
    if nvidia:
        return "medium"
    return "small" if ram_gb >= 8 else "base"


def model_repo(size: str) -> str:
    return f"Systran/faster-whisper-{size}"


@lru_cache(maxsize=1)
def has_nvidia_card() -> bool:
    return shutil.which("nvidia-smi") is not None


def model_for_this_computer() -> str:
    from app.services.system_check import ram_gb

    return choose_model(has_nvidia_card(), ram_gb())


def package_ready() -> bool:
    """faster-whisper is installed with an audio library it works with."""
    importlib.invalidate_caches()  # the add-on may have been installed while the app runs
    if importlib.util.find_spec("faster_whisper") is None:
        return False
    try:
        return int(importlib.metadata.version("av").split(".")[0]) < 19
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return False


def model_ready(size: str) -> bool:
    """The model's files are already on this computer (no download needed)."""
    importlib.invalidate_caches()
    if importlib.util.find_spec("huggingface_hub") is None:
        return False
    from huggingface_hub import try_to_load_from_cache

    return all(
        isinstance(try_to_load_from_cache(model_repo(size), name, cache_dir=models_hub_dir()), str)
        for name in MODEL_FILES
    )


def download_model(size: str) -> None:
    """Download one model into the app's models folder (blocking; Install button only)."""
    from huggingface_hub import snapshot_download

    snapshot_download(model_repo(size), allow_patterns=MODEL_FILES, cache_dir=models_hub_dir())


def transcriber_ready() -> bool:
    return settings.enable_local_gpu and package_ready() and model_ready(model_for_this_computer())


def max_seconds() -> int | None:
    return None if has_nvidia_card() else MAX_SECONDS_ON_PROCESSOR


async def transcribe(file_path: str | Path) -> OcrOutcome:
    """Text spoken in an audio or video file, and how it was obtained."""
    if not transcriber_ready():
        return OcrOutcome("", SOURCE_WAITING)
    from app.workers.gpu_service import gpu_manager

    try:
        text = await gpu_manager.run_whisper_transcription(
            openable_path(file_path),
            model_size=model_for_this_computer(),
            max_seconds=max_seconds(),
        )
    except Exception as exc:
        logger.warning("Could not transcribe %s: %s", file_path, exc)
        return OcrOutcome("", SOURCE_FAILED)
    return OcrOutcome(text, SOURCE_WHISPER) if text.strip() else OcrOutcome("", SOURCE_NO_TEXT)
