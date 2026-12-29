"""Optional add-ons the user installs from the System Check page.

Nothing is installed until the user clicks Install and confirms the download size. The
install runs in the background in the API: ``pip install`` of a fixed package into this
app's own Python (an installed app: into an environment in its data folder, see
``app.addon_env``), then the model files. Only public files are downloaded; nothing is sent.
This is the only place a model is downloaded: reading and searching load from disk.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app import addon_env, paths
from app.config import REPO_ROOT, settings
from app.services import activity, embeddings, local_ai, model_store, transcription

logger = logging.getLogger("solid_engine.addons")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PIP_TIMEOUT = 30 * 60

LABELS = {
    "gpu": "NVIDIA GPU acceleration (PyTorch CUDA, BGE-M3 & Docling)",
    "transcription": "Transcription (speech in audio and video)",
    "search": "Smart search (search by meaning)",
    "local_ai": "Local AI (private file sorting)",
    "restic": "Versioned, encrypted backups (restic)",
    "rclone": "Cloud copy (rclone)",
}
GPU_TORCH_INDEX_URL = "https://download.pytorch.org/whl/cu124"
GPU_TORCH_MB = 2500
GPU_EXTRAS_MB = 350
# docling is pinned: it decides which model files are loaded (app/services/model_pins.py).
GPU_EXTRA_PACKAGES = ["sentence-transformers>=3.3.0", "docling==2.159.2"]
# What has to import for an installed app's add-on environment to count as ready.
ENV_MODULES = {
    "gpu": ["torch", "sentence_transformers", "docling"],
    "transcription": ["faster_whisper"],
    "search": ["onnxruntime", "tokenizers", "huggingface_hub"],
}
# Command-line tools installed with winget (about 30 MB / 60 MB).
WINGET_TOOLS: dict[str, dict[str, Any]] = {
    "restic": {"id": "restic.restic", "mb": 30, "part": "restic (the backup tool)", "hint": ""},
    "rclone": {
        "id": "Rclone.Rclone",
        "mb": 60,
        "part": "rclone (the cloud copy tool)",
        "hint": "Run 'rclone config' once to connect your cloud account.",
    },
}
_state: dict[str, dict[str, Any]] = {}  # key -> {"state", "step", "error"}
_tasks: set[asyncio.Task] = set()
_stops: dict[str, threading.Event] = {}  # set by the Stop button
STOPPED = "Stopped. Press Install to go on."


class AddonBusy(Exception):
    """The add-on is already installing."""


class Stopped(RuntimeError):
    """The owner pressed Stop."""


@dataclass(frozen=True)
class Part:
    """One download of an add-on: a Python package set or a model."""

    name: str
    mb: int
    ready: Callable[[], bool]
    install: Callable[..., None]
    progress: bool = False  # install(step) reports its own progress text
    packages: bool = False  # Python packages: checked by import before anything uses them
    model: str = ""  # "search" or "scan": kept in the models folder, room is checked first


def _parts(key: str) -> list[Part]:
    if key == "gpu":
        return _gpu_parts()
    if key == "transcription":
        size = transcription.model_for_this_computer()
        return [
            Part(
                "the transcription add-on",
                transcription.PACKAGE_MB,
                transcription.package_ready,
                lambda: _pip_install(transcription.PACKAGES, addon="transcription"),
                packages=True,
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
                lambda: _pip_install(embeddings.RUNTIME_PACKAGES, addon="search"),
                packages=True,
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
    if key in WINGET_TOOLS:
        tool = WINGET_TOOLS[key]
        return [
            Part(
                tool["part"],
                tool["mb"],
                lambda: shutil.which(key) is not None,
                lambda: _winget_install(tool["id"], key, tool["part"], tool["hint"]),
            )
        ]
    raise KeyError(key)


def _winget_install(package_id: str, exe: str, name: str, hint: str) -> None:
    """Install a command-line tool with winget (Windows only); other systems install it themselves."""
    if sys.platform != "win32":
        raise RuntimeError(f"Install {exe} with your package manager, then press Install again.")
    proc = subprocess.run(
        [
            "winget",
            "install",
            "--id",
            package_id,
            "-e",
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        capture_output=True,
        text=True,
        timeout=30 * 60,
        check=False,
        creationflags=_NO_WINDOW,
    )
    links = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links"
    if links.is_dir() and str(links) not in os.environ.get("PATH", ""):
        os.environ["PATH"] = f"{os.environ.get('PATH', '')}{os.pathsep}{links}"  # use it right away
    if proc.returncode != 0 or shutil.which(exe) is None:
        logger.warning(
            "winget install %s failed:\n%s", package_id, (proc.stdout + proc.stderr)[-2000:]
        )
        raise RuntimeError(
            f"{name} could not be installed automatically. Install {exe} yourself, "
            f"then press Install again. {hint}".strip()
        )


def _cuda_torch_ready() -> bool:
    importlib.invalidate_caches()
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _gpu_extras_ready() -> bool:
    importlib.invalidate_caches()
    return (
        importlib.util.find_spec("sentence_transformers") is not None
        and importlib.util.find_spec("docling") is not None
    )


def _install_cuda_torch() -> None:
    if shutil.which("nvidia-smi") is None:
        raise RuntimeError("No NVIDIA graphics card was detected on this PC.")
    _pip_install(
        ["torch>=2.4.0"],
        extra_args=["--index-url", GPU_TORCH_INDEX_URL],
        locked=False,
        addon="gpu",
    )


def _gpu_parts() -> list[Part]:
    return [
        Part(
            "PyTorch with CUDA 12.4",
            GPU_TORCH_MB,
            _cuda_torch_ready,
            _install_cuda_torch,
            packages=True,
        ),
        Part(
            "GPU search & scan add-ons (BGE-M3 & Docling)",
            GPU_EXTRAS_MB,
            _gpu_extras_ready,
            lambda: _pip_install(GPU_EXTRA_PACKAGES, locked=False, addon="gpu"),
            packages=True,
        ),
        _model_part(
            "search",
            "the large search model (BGE-M3)",
            model_store.SEARCH_MB,
            model_store.search_ready,
        ),
        _model_part(
            "scan",
            "the scan-reading models (Docling)",
            model_store.SCAN_MB,
            model_store.scan_ready,
        ),
    ]


def _model_part(which: str, name: str, mb: int, ready: Callable[[], bool]) -> Part:
    def install(step: Callable[[str], None]) -> None:
        stop = _stops.setdefault("gpu", threading.Event())
        _download_models(which, name, mb, step, stop)

    return Part(name, mb, ready, install, progress=True, model=which)


def _download_models(
    which: str, name: str, mb: int, step: Callable[[str], None], stop: threading.Event
) -> None:
    """Fetch in a process of its own, so Stop ends the download at once."""
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            [sys.executable, "-m", "app.services.model_store", which],
            cwd=REPO_ROOT / "backend",
            stdout=subprocess.DEVNULL,
            stderr=errors,
            creationflags=_NO_WINDOW,
        )
        try:
            while process.poll() is None:
                step(f"Downloading {name}: {model_store.downloaded_mb(which)} of about {mb} MB")
                if stop.wait(1):
                    raise Stopped(STOPPED)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode != 0:
            errors.seek(0)
            logger.warning("Model download failed:\n%s", errors.read()[-2000:])
            raise RuntimeError(
                "The download did not finish. Check the internet connection and the free disk "
                "space, then press Install."
            )


def _check_room(parts: list[Part]) -> None:
    """What would not fit on its disk: say so before anything is downloaded.

    The models, and in an installed app also the packages, which go into its data folder (by
    their download size; unpacked they take more).
    """
    needs: list[tuple[str, Path, int]] = []
    models = sum(
        max(0, part.mb - model_store.downloaded_mb(part.model))
        for part in parts
        if part.model and not part.ready()
    )
    if models:
        needs.append(("models", Path(settings.models_dir), models))
    if addon_env.used():
        packages = sum(part.mb for part in parts if part.packages and not part.ready())
        if packages:
            needs.append(("add-on", paths.DATA_HOME, packages))
    drives: dict[int, int] = {}  # what one drive has to take in all
    for what, folder, mb in needs:
        folder.mkdir(parents=True, exist_ok=True)
        drive = folder.stat().st_dev
        drives[drive] = drives.get(drive, 0) + mb
        free = shutil.disk_usage(folder).free // 1_000_000
        if free < drives[drive]:
            raise RuntimeError(
                f"Not enough free disk space for the {what}: about {drives[drive]} MB is still "
                f"to come and {free} MB is free. Nothing was downloaded."
            )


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
    if state["state"] == "installing" and key in _stops and _stops[key].is_set():
        state = {**state, "step": "Stopping... (a package install finishes first)"}
    note = None
    if key == "gpu" and not ready and _gpu_extras_ready():
        if not (model_store.search_ready() and model_store.scan_ready()):
            note = "Models missing, press Install."
    return {
        "key": key,
        "label": LABELS[key],
        "ready": ready,
        "download_mb": sum(mb for _, mb in todo),
        "downloads": [name for name, mb in todo if mb],  # not "start Ollama", which is free
        "note": note,
        **state,
    }


def list_addons() -> list[dict[str, Any]]:
    return [describe(key) for key in LABELS]


def _pip_install(
    requirements: list[str],
    extra_args: list[str] | None = None,
    *,
    locked: bool = True,
    addon: str,
) -> None:
    """Install add-on packages, at the versions in constraints.txt unless `locked` is off."""
    constraints = REPO_ROOT / "backend" / "constraints.txt"
    if locked and constraints.is_file():
        extra_args = [*(extra_args or []), "-c", str(constraints)]
    python = addon_env.begin(addon) if addon_env.used() else sys.executable
    proc = subprocess.run(
        [
            python,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            *(extra_args or []),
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
    parts = _parts(key)
    _check_room(parts)
    for part in parts:
        if key in ENV_MODULES and not part.packages:  # a model download needs the packages
            addon_env.finish(key, ENV_MODULES)
        if not part.ready():
            if _stops.setdefault(key, threading.Event()).is_set():
                raise Stopped(STOPPED)
            step(
                f"Downloading {part.name} (about {part.mb} MB)..."
                if part.mb
                else f"Starting {part.name}..."
            )
            if part.progress:
                part.install(step)
            else:
                part.install()
    if key in ENV_MODULES:
        addon_env.finish(key, ENV_MODULES)
    # Every step ran: each part must now be found, or the Install button would just come back.
    missing = [part.name for part in parts if not part.ready()]
    if missing:
        raise RuntimeError(
            f"The install finished, but the app still cannot find {' and '.join(missing)}. "
            "Press Install again; if this repeats, restart Solid Engine."
        )


async def _run(key: str) -> None:
    from app.modules.system_check.check import get_system_check

    def step(text: str) -> None:
        _state[key] = {"state": "installing", "step": text, "error": None}

    failure: str | None = None
    try:
        await asyncio.to_thread(_install, key, step)
        await asyncio.to_thread(embeddings.active_model, True)  # use a new search model now
        _state[key] = {"state": "done", "step": "Installed.", "error": None}
        logger.info("Add-on installed: %s", key)
    except Exception as exc:
        failure = type(exc).__name__
        logger.warning("Add-on %s failed to install: %s", key, exc)
        _state[key] = {"state": "failed", "step": "", "error": str(exc) or type(exc).__name__}
    await activity.record(
        "add-on install finished",
        "failed" if failure else "done",
        actor="you",
        target_kind="addon",
        target_id=key,
        error=failure,
    )
    await get_system_check(refresh=True)


async def check_again_after_update() -> None:
    """At the API's start: add-ons checked with another app or Python are tried again, with no
    download. Only one that no longer loads asks to be installed again."""
    keys = [key for key in addon_env.to_check_again() if key in ENV_MODULES]
    if not keys:
        return
    from app.modules.system_check.check import get_system_check

    step = "Checking that it still loads after the update..."
    for key in keys:  # Install stays off until each has its answer
        _state[key] = {"state": "installing", "step": step, "error": None}
    for key in keys:
        try:
            await asyncio.to_thread(addon_env.finish, key, ENV_MODULES)
            _state[key] = {"state": "done", "step": "Installed.", "error": None}
        except Exception as exc:
            logger.warning("Add-on %s does not load after the update: %s", key, type(exc).__name__)
            _state[key] = {
                "state": "failed",
                "step": "",
                "error": "This add-on no longer loads after the update. Press Install again.",
            }
    await asyncio.to_thread(embeddings.active_model, True)
    await get_system_check(refresh=True)


def stop_install(key: str) -> dict[str, Any]:
    """A model download ends at once; a package install finishes, then nothing more starts."""
    if key not in LABELS:
        raise KeyError(key)
    if _state.get(key, {}).get("state") == "installing":
        _stops.setdefault(key, threading.Event()).set()
    return describe(key)


def start_install(key: str) -> dict[str, Any]:
    """Start installing in the background; poll ``describe`` for progress."""
    if key not in LABELS:
        raise KeyError(key)
    if _state.get(key, {}).get("state") == "installing":
        raise AddonBusy(key)
    _stops[key] = threading.Event()
    _state[key] = {"state": "installing", "step": "Starting...", "error": None}
    task = asyncio.create_task(_run(key))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return describe(key)
