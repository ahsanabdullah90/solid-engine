"""Local AI (Ollama): which model this computer uses, whether it is ready, and how to install it.

Local AI only ever *suggests* a sort; it never moves or links a file on its own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from app import part_status
from app.config import settings
from app.services import hardware

logger = logging.getLogger("solid_engine.local_ai")

MIN_VISION_VRAM_GB = 7.5
OLLAMA_MB = 1000
TEXT_MODEL_MB = 1900
VISION_MODEL_MB = 5500
READY_CACHE_SECONDS = 60.0
HARDWARE_CACHE_SECONDS = 600.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)
_BREAKAWAY = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)

_ready_cache: dict[str, tuple[float, bool]] = {}
_hardware: dict[str, object] = {}  # "at" -> monotonic time, "value" -> (vram_gb, cuda_ready)


# ------------------------------------------------------------------ which model
def pick_local_model(vram_gb: float | None, cuda_ready: bool) -> str:
    """The vision model on an NVIDIA card with about 8 GB or more, else the small text model."""
    if vram_gb is not None and vram_gb >= MIN_VISION_VRAM_GB and cuda_ready:
        return settings.local_vlm_model
    return settings.local_text_model


def supports_images(model: str) -> bool:
    return model == settings.local_vlm_model


def model_mb(model: str) -> int:
    return VISION_MODEL_MB if supports_images(model) else TEXT_MODEL_MB


def current_model_sync() -> str:
    """The model for this computer (hardware looked up once every 10 minutes). Blocking."""
    now = time.monotonic()
    if not _hardware or now - float(_hardware["at"]) > HARDWARE_CACHE_SECONDS:  # type: ignore[arg-type]
        _name, vram = hardware.graphics()
        cuda = vram is not None and hardware.cuda_ready()
        _hardware.update({"at": now, "value": (vram, bool(cuda))})
    vram_gb, cuda_ready = _hardware["value"]  # type: ignore[misc]
    return pick_local_model(vram_gb, cuda_ready)  # type: ignore[arg-type]


async def current_model() -> str:
    return await asyncio.to_thread(current_model_sync)


# ------------------------------------------------------------------ is it ready
CLOUD_COPY = "the local model is a copy of one of Ollama's cloud models"
_cloud_copies: set[str] = set()  # models last seen to really run somewhere else


def runs_here(tags: dict, model: str) -> bool:
    """The model is downloaded and runs on this computer, going by Ollama's model list.

    A cloud model can be copied under an ordinary name; the list then says where it runs.
    """
    found = [m for m in tags.get("models", []) if m.get("name") in (model, f"{model}:latest")]
    elsewhere = any(m.get("remote_host") or m.get("remote_model") for m in found)
    (_cloud_copies.add if elsewhere else _cloud_copies.discard)(model)
    return bool(found) and not elsewhere


def refused_reason(model: str) -> str:
    """Why local AI is off for this model, in plain words; empty when nothing forbids it."""
    return settings.local_ai_refused or (CLOUD_COPY if model in _cloud_copies else "")


async def local_ai_ready(model: str, *, use_cache: bool = True) -> bool:
    """Ollama answers and the model is downloaded. Cheap (2 s limit) and cached for 60 s."""
    now = time.monotonic()
    hit = _ready_cache.get(model)
    if use_cache and hit is not None and now - hit[0] < READY_CACHE_SECONDS:
        return hit[1]
    ready = False
    try:
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            resp = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            resp.raise_for_status()
        ready = runs_here(resp.json(), model)
    except Exception:
        ready = False
    _ready_cache[model] = (now, ready)
    return ready


def forget_ready_cache() -> None:
    _ready_cache.clear()


# ------------------------------------------------------------------ install (runs in a thread)
def ollama_exe() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if sys.platform == "win32" and local:
        candidate = Path(local) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.exists():
            return str(candidate)
    return None


def ollama_reachable() -> bool:
    try:
        resp = httpx.get(
            f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=2.0, trust_env=False
        )
        resp.raise_for_status()
        return True
    except Exception:
        return False


def model_downloaded(model: str) -> bool:
    try:
        resp = httpx.get(
            f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=2.0, trust_env=False
        )
        resp.raise_for_status()
        return runs_here(resp.json(), model)
    except Exception:
        return False


def install_ollama() -> None:
    """Install Ollama with winget on Windows; other systems install it themselves."""
    if sys.platform != "win32":
        raise RuntimeError("Install Ollama from ollama.com, then press Install again.")
    proc = subprocess.run(
        [
            "winget",
            "install",
            "--id",
            "Ollama.Ollama",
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
    if proc.returncode != 0 or ollama_exe() is None:
        logger.warning("winget install Ollama failed:\n%s", (proc.stdout + proc.stderr)[-2000:])
        raise RuntimeError(
            "Ollama could not be installed automatically. Install it from ollama.com, "
            "then press Install again."
        )


def _require_allowed() -> None:
    if settings.local_ai_refused:
        raise RuntimeError(f"Local AI is off: {settings.local_ai_refused}.")


# Starts the program given to it and leaves, so that the program's parent is gone.
_START_AND_LEAVE = """
import subprocess, sys
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(subprocess.Popen(sys.argv[2:], creationflags=int(sys.argv[1]), close_fds=True, **quiet).pid)
"""


def _launch_through_a_step(command: list[str]) -> int:
    """Windows, under the supervisor: closing a part by force follows parent numbers, so the
    program is started by a step in between that leaves at once. Returns its process number."""
    flags = _NO_WINDOW | _DETACHED

    def launch(outside: int) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", "-c", _START_AND_LEAVE, str(flags), *command],
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW | outside,
            check=False,
            timeout=30,
        )

    try:
        step = launch(_BREAKAWAY)
    except PermissionError:  # in a job that lets no member leave
        step = launch(0)
    if step.returncode != 0:
        raise OSError(f"Could not start it: {step.stderr.strip()[-500:]}")
    return int(step.stdout)


def _launch_on_its_own(command: list[str]) -> subprocess.Popen | int:
    """Ollama is the person's own program: it stays when the app and its parts are closed."""
    if sys.platform == "win32" and part_status.is_part():
        return _launch_through_a_step(command)

    def launch(flags: int) -> subprocess.Popen:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
            start_new_session=True,  # Linux: outside the process group of the part that asked
        )

    try:
        return launch(_NO_WINDOW | _DETACHED | _BREAKAWAY)  # Windows: outside the supervisor's job
    except PermissionError:  # in a job that lets no member leave
        return launch(_NO_WINDOW | _DETACHED)


def start_ollama(wait_seconds: float = 30.0) -> None:
    """Start ``ollama serve`` in the background and wait until it answers."""
    _require_allowed()
    exe = ollama_exe()
    if exe is None:
        raise RuntimeError("Ollama is not installed. Install it from ollama.com, then try again.")
    _launch_on_its_own([exe, "serve"])
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if ollama_reachable():
            return
        time.sleep(1.0)
    raise RuntimeError("Ollama did not start. Open the Ollama app, then press Install again.")


def pull_model(model: str, step: Callable[[str], None]) -> None:
    """Download a model through Ollama's pull API, reporting percent in the step text."""
    _require_allowed()
    last = ""
    try:
        with httpx.stream(
            "POST",
            f"{settings.ollama_base_url.rstrip('/')}/api/pull",
            json={"model": model, "stream": True},
            timeout=httpx.Timeout(30.0, read=600.0),
            trust_env=False,
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise RuntimeError(f"Ollama could not download {model}: {data['error']}")
                total, done = data.get("total"), data.get("completed")
                text = str(data.get("status", ""))
                if total and done is not None:
                    text = f"{text} {int(100 * done / total)}%"
                if text and text != last:
                    last = text
                    step(f"Downloading {model}: {text}")
    except httpx.HTTPError as exc:
        raise RuntimeError(
            "The model download did not finish. Check the internet connection."
        ) from exc
    forget_ready_cache()
