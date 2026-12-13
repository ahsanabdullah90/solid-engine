"""Optional add-ons the user installs from the System Check page.

Nothing is installed until the user clicks Install and confirms the download size. The
install runs in the background in the API: ``pip install`` of a fixed package into this
app's own Python, then the model files. Only public files are downloaded; nothing is sent.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.services import embeddings, local_ai, transcription

logger = logging.getLogger("solid_engine.addons")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PIP_TIMEOUT = 30 * 60

LABELS = {
    "transcription": "Transcription (speech in audio and video)",
    "search": "Smart search (search by meaning)",
    "local_ai": "Local AI (private file sorting)",
}
_state: dict[str, dict[str, Any]] = {}  # key -> {"state", "step", "error"}
_tasks: set[asyncio.Task] = set()


class AddonBusy(Exception):
    """The add-on is already installing."""


@dataclass(frozen=True)
class Part:
    """One download of an add-on: a Python package set or a model."""

    name: str
    mb: int
    ready: Callable[[], bool]
    install: Callable[..., None]
    progress: bool = False  # install(step) reports its own progress text


def _parts(key: str) -> list[Part]:
    if key == "transcription":
        size = transcription.model_for_this_computer()
        return [
            Part(
                "the transcription add-on",
                transcription.PACKAGE_MB,
                transcription.package_ready,
                lambda: _pip_install(transcription.PACKAGES),
            ),
            Part(
                f"the {size} speech model",
                transcription.MODEL_MB[size],
                lambda: transcription.model_ready(size),
                lambda: transcription.download_model(size),
            ),
        ]
    if key == "search":
        return [
            Part(
                "the search add-on",
                embeddings.RUNTIME_MB,
                embeddings.runtime_ready,
                lambda: _pip_install(embeddings.RUNTIME_PACKAGES),
            ),
            Part(
                "the multilingual search model",
                embeddings.SMALL_MB,
                embeddings.small_model_ready,
                embeddings.download_small_model,
            ),
        ]
    if key == "local_ai":
        return _local_ai_parts()
    raise KeyError(key)


def _local_ai_parts() -> list[Part]:
    model = local_ai.current_model_sync()
    return [
        Part(
            "Ollama (the local AI runner)",
            local_ai.OLLAMA_MB,
            lambda: local_ai.ollama_exe() is not None,
            local_ai.install_ollama,
        ),
        Part(
            "Ollama running in the background", 0, local_ai.ollama_reachable, local_ai.start_ollama
        ),
        Part(
            f"the {model} model",
            local_ai.model_mb(model),
            lambda: local_ai.model_downloaded(model),
            lambda step: local_ai.pull_model(model, step),
            progress=True,
        ),
    ]


def describe(key: str) -> dict[str, Any]:
    if key not in LABELS:
        raise KeyError(key)
    todo = [(part.name, part.mb) for part in _parts(key) if not part.ready()]
    ready = not todo
    state = _state.get(key, {"state": "idle", "step": "", "error": None})
    return {
        "key": key,
        "label": LABELS[key],
        "ready": ready,
        "download_mb": sum(mb for _, mb in todo),
        "downloads": [name for name, mb in todo if mb],  # not "start Ollama", which is free
        **state,
    }


def list_addons() -> list[dict[str, Any]]:
    return [describe(key) for key in LABELS]


def _pip_install(requirements: list[str]) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            *requirements,
        ],
        capture_output=True,
        text=True,
        timeout=PIP_TIMEOUT,
        check=False,
        creationflags=_NO_WINDOW,
    )
    if proc.returncode != 0:
        logger.warning(
            "pip install %s failed:\n%s", requirements, proc.stdout[-2000:] + proc.stderr[-2000:]
        )
        raise RuntimeError("The download or install did not finish. Check the internet connection.")


def _install(key: str, step: Callable[[str], None]) -> None:
    for part in _parts(key):
        if not part.ready():
            step(
                f"Downloading {part.name} (about {part.mb} MB)..."
                if part.mb
                else f"Starting {part.name}..."
            )
            if part.progress:
                part.install(step)
            else:
                part.install()


async def _run(key: str) -> None:
    from app.services.system_check import get_system_check

    def step(text: str) -> None:
        _state[key] = {"state": "installing", "step": text, "error": None}

    try:
        await asyncio.to_thread(_install, key, step)
        await asyncio.to_thread(embeddings.active_model, True)  # use a new search model now
        _state[key] = {"state": "done", "step": "Installed.", "error": None}
        logger.info("Add-on installed: %s", key)
    except Exception as exc:
        logger.warning("Add-on %s failed to install: %s", key, exc)
        _state[key] = {"state": "failed", "step": "", "error": str(exc) or type(exc).__name__}
    await get_system_check(refresh=True)


def start_install(key: str) -> dict[str, Any]:
    """Start installing in the background; poll ``describe`` for progress."""
    if key not in LABELS:
        raise KeyError(key)
    if _state.get(key, {}).get("state") == "installing":
        raise AddonBusy(key)
    _state[key] = {"state": "installing", "step": "Starting...", "error": None}
    task = asyncio.create_task(_run(key))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return describe(key)
