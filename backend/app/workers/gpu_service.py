from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

from app.config import models_hub_dir, settings
from app.services import model_store, transcription
from app.services.embeddings import quiet_onnxruntime
from app.services.incidents import circuit_breakers, report_outage, report_recovery

logger = logging.getLogger("solid_engine.gpu")

GPU_INTERACTIVE_PENDING_KEY = "solid_engine:gpu:interactive_pending"
GPU_HEAVY_LOCK_KEY = "solid_engine:gpu:heavy_lock"
GPU_WORKER_TELEMETRY_KEY = "solid_engine:gpu:worker_telemetry"

# Written after a transcript that stops early; the upload check looks for it.
TRANSCRIPT_CUT = "[Transcript of the first "
MAX_TRANSCRIPT_CHARS = 32_000


def _scan_converter() -> Any:
    """Docling set to the models on this computer: with these paths it fetches nothing."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

    model_store.prepare_scan_models()
    found = model_store.ocr_files()
    if found is None:
        raise model_store.ModelsMissing(
            "The text-reading files are missing: press Install for the add-on."
        )
    backend, paths = found
    options = PdfPipelineOptions(
        artifacts_path=str(model_store.scan_folder()),
        ocr_options=RapidOcrOptions(backend=backend, **paths),
    )
    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=options),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=options),
        }
    )


async def _to_the_end(work: Callable[[], str]) -> str:
    """Run `work` in a thread, and come back only when that thread has ended.

    A thread cannot be stopped. A cancel that returned at once would give the lock back while the
    model still works, and a second heavy model could be loaded beside it.
    """
    running = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        while not running.done():
            with contextlib.suppress(BaseException):
                await asyncio.wait([running])
        if not running.cancelled():
            running.exception()  # seen: the cancel is what is passed on
        raise


class DistributedGpuCoordinator:
    """Cross-process Redis GPU coordination between FastAPI interactive requests and ARQ workers."""

    async def _acquire_client(self, redis_client: Any = None) -> tuple[Any, bool]:
        if redis_client is not None:
            return redis_client, False
        return Redis.from_url(settings.redis_url, decode_responses=True), True

    async def has_interactive_waiter(self, redis_client: Any = None) -> bool:
        client = None
        owned = False
        try:
            client, owned = await self._acquire_client(redis_client)
            val = await client.get(GPU_INTERACTIVE_PENDING_KEY)
            return int(val or 0) > 0
        except Exception:
            return False
        finally:
            if owned and client is not None:
                await client.aclose()

    @asynccontextmanager
    async def interactive_guard(self, redis_client: Any = None):
        """Signal active interactive query priority to background workers while running."""
        client = None
        owned = False
        incremented = False
        try:
            client, owned = await self._acquire_client(redis_client)
            await client.incr(GPU_INTERACTIVE_PENDING_KEY)
            await client.expire(GPU_INTERACTIVE_PENDING_KEY, 20)
            incremented = True
        except Exception:
            incremented = False

        try:
            yield
        finally:
            if incremented and client is not None:
                try:
                    remaining = await client.decr(GPU_INTERACTIVE_PENDING_KEY)
                    if int(remaining) <= 0:
                        await client.delete(GPU_INTERACTIVE_PENDING_KEY)
                except Exception:
                    pass
            if owned and client is not None:
                try:
                    await client.aclose()
                except Exception:
                    pass

    @asynccontextmanager
    async def heavy_lock(
        self,
        *,
        priority: str = "background",
        ttl_seconds: int = 120,
        wait_timeout: float = 30.0,
        redis_client: Any = None,
    ):
        """Coordinate exclusive heavy VRAM access across processes with interactive priority."""
        client = None
        owned = False
        token = str(uuid.uuid4())
        acquired = False
        try:
            client, owned = await self._acquire_client(redis_client)
            deadline = time.monotonic() + wait_timeout
            while True:
                if priority == "background":
                    val = await client.get(GPU_INTERACTIVE_PENDING_KEY)
                    if int(val or 0) > 0 and time.monotonic() < deadline:
                        await asyncio.sleep(0.15)
                        continue
                ok = await client.set(GPU_HEAVY_LOCK_KEY, token, nx=True, ex=ttl_seconds)
                if ok:
                    acquired = True
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.2)
        except Exception:
            acquired = False

        renewing = None
        if acquired:
            held = client
            assert held is not None

            async def renew() -> None:
                while True:  # the work may take far longer than the lock lasts on its own
                    await asyncio.sleep(ttl_seconds / 3)
                    with contextlib.suppress(Exception):
                        if await held.get(GPU_HEAVY_LOCK_KEY) == token:
                            await held.expire(GPU_HEAVY_LOCK_KEY, ttl_seconds)

            renewing = asyncio.create_task(renew())
        try:
            yield
        finally:
            if renewing is not None:
                renewing.cancel()
            if acquired and client is not None:
                try:
                    current = await client.get(GPU_HEAVY_LOCK_KEY)
                    if current == token:
                        await client.delete(GPU_HEAVY_LOCK_KEY)
                except Exception:
                    pass
            if owned and client is not None:
                try:
                    await client.aclose()
                except Exception:
                    pass


class LocalGpuManager:
    """Hardware-adaptive local AI & GPU manager with automatic CPU fallback.

    On NVIDIA GPUs (e.g., 8 GB VRAM):
    - Always-warm (~1.5GB): active embedding model (such as BAAI/bge-m3 in FP16).
    - Exclusive on-demand (~2.5-3.5GB): Docling OCR OR faster-whisper, never loaded together,
      automatically evicted after GPU_IDLE_UNLOAD_SECONDS to prevent VRAM OOM.

    On processor-only, AMD/Intel, or low-RAM PCs:
    - Runs models on CPU with safe thread/duration limits and without assuming CUDA VRAM.
    """

    def __init__(self) -> None:
        self._heavy_lock = asyncio.Lock()
        self.coordinator = DistributedGpuCoordinator()
        self._embedder: Any = None
        self._docling: Any = None
        self._whisper: Any = None
        self._whisper_size: str | None = None
        self._last_heavy_used: float = 0.0

    def _cuda_available(self) -> bool:
        if not settings.enable_local_gpu:
            return False
        try:
            import torch

            return bool(torch.cuda.is_available())
        except ImportError:
            return False

    def _clear_cuda_cache(self) -> None:
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

    def _unload_heavy_models(self) -> None:
        unloaded = []
        if self._docling is not None:
            self._docling = None
            unloaded.append("docling")
        if self._whisper is not None:
            self._whisper = None
            unloaded.append("faster-whisper")
        if unloaded:
            self._clear_cuda_cache()
            logger.info("Evicted heavy GPU models to free VRAM: %s", ", ".join(unloaded))

    def maybe_evict_idle(self) -> None:
        if (
            self._last_heavy_used
            and (time.monotonic() - self._last_heavy_used) >= settings.gpu_idle_unload_seconds
        ):
            self._unload_heavy_models()
            self._last_heavy_used = 0.0

    def _get_embedder(self):
        if self._embedder is None:
            from sentence_transformers import SentenceTransformer

            folder = model_store.search_folder()
            if folder is None:
                raise model_store.ModelsMissing(
                    "The search model is missing: press Install for the add-on."
                )
            device = "cuda" if self._cuda_available() else "cpu"
            model_kwargs = {"torch_dtype": "float16"} if device == "cuda" else {}
            logger.info("Loading embedding model %s on %s", settings.embedding_model, device)
            quiet_onnxruntime()
            self._embedder = SentenceTransformer(
                str(folder),
                device=device,
                model_kwargs=model_kwargs,
                cache_folder=str(models_hub_dir()),
                local_files_only=True,  # only Install downloads
            )
        return self._embedder

    async def embed_texts(
        self, texts: list[str], *, priority: str = "background"
    ) -> list[list[float]]:
        """Generate L2-normalized 1024-dim embeddings (safe to keep resident on 8GB VRAM)."""
        if not texts or not settings.enable_local_gpu:
            return []

        def _run() -> list[list[float]]:
            try:
                model = self._get_embedder()
            except model_store.ModelsMissing as exc:
                logger.warning("%s", exc)
                return []
            except ImportError:
                # Optional "gpu" packages not installed: keep sorting files, without vectors.
                logger.warning("sentence-transformers is not installed; semantic search is off.")
                return []
            vectors = model.encode(
                texts,
                batch_size=8,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
            return [vec.tolist() for vec in vectors]

        if priority == "interactive":
            async with self.coordinator.interactive_guard():
                return await asyncio.to_thread(_run)
        return await asyncio.to_thread(_run)

    async def run_docling_ocr(self, file_path: str | Path, *, priority: str = "background") -> str:
        """Run on-demand local OCR/layout parsing with Docling under exclusive VRAM lock."""
        if circuit_breakers.is_open("gpu"):
            logger.info("GPU OCR skipped while its circuit breaker is open (recent failures).")
            return ""
        if not await asyncio.to_thread(model_store.scan_ready):
            logger.warning("Scan-reading models are missing: press Install for the add-on.")
            return ""
        async with self.coordinator.heavy_lock(priority=priority):
            async with self._heavy_lock:
                if self._whisper is not None:
                    self._unload_heavy_models()

                def _convert() -> str:
                    if self._docling is None:
                        logger.info("Loading Docling converter on demand")
                        quiet_onnxruntime()
                        self._docling = _scan_converter()
                    result = self._docling.convert(str(file_path))
                    return result.document.export_to_markdown()

                try:
                    text = await _to_the_end(_convert)
                    self._last_heavy_used = time.monotonic()
                    report_recovery("gpu")
                    return text  # the caller checks all of it before it cuts
                except model_store.ModelsMissing as exc:  # not a fault of the graphics card
                    logger.warning("%s", exc)
                    return ""
                except Exception as exc:
                    logger.warning("Docling OCR failed for %s: %s", file_path, exc)
                    await report_outage("gpu", "gpu", exc)
                    return ""

    def _load_whisper(self, model_size: str) -> Any:
        """Load a downloaded faster-whisper model: NVIDIA card when it works, else processor."""
        from faster_whisper import WhisperModel

        folder = transcription.model_folder(model_size)
        if folder is None:
            raise model_store.ModelsMissing(f"The {model_size} speech model is missing.")
        quiet_onnxruntime()  # its speech detector runs on onnxruntime
        devices = ["cpu"]
        try:
            import ctranslate2

            if settings.enable_local_gpu and ctranslate2.get_cuda_device_count() > 0:
                devices.insert(0, "cuda")
        except Exception:
            pass
        for device in devices:
            compute = "int8_float16" if device == "cuda" else "int8"
            try:
                logger.info("Loading faster-whisper (%s, %s) on %s", model_size, compute, device)
                return WhisperModel(str(folder), device=device, compute_type=compute)
            except Exception:
                if device == devices[-1]:
                    raise
                logger.warning("faster-whisper could not use the graphics card; using processor")
        raise RuntimeError("unreachable")

    async def run_whisper_transcription(
        self,
        file_path: str | Path,
        *,
        model_size: str = "medium",
        max_seconds: int | None = None,
        priority: str = "background",
    ) -> str:
        """Transcribe speech locally with faster-whisper INT8. Raises if it cannot run.

        ``max_seconds`` stops after that much audio (processor-only computers).
        """
        async with self.coordinator.heavy_lock(priority=priority):
            async with self._heavy_lock:
                if self._docling is not None:
                    self._unload_heavy_models()

                def _transcribe() -> str:
                    if self._whisper is None or self._whisper_size != model_size:
                        self._whisper = self._load_whisper(model_size)
                        self._whisper_size = model_size
                    segments, _ = self._whisper.transcribe(
                        str(file_path), beam_size=3, vad_filter=True
                    )
                    parts, cut = [], False
                    for seg in segments:  # decoded lazily: stopping early saves the time
                        if max_seconds and seg.start >= max_seconds:
                            cut = True
                            break
                        parts.append(seg.text.strip())
                    text = " ".join(p for p in parts if p).strip()
                    note = ""
                    if cut and text:
                        note = f"\n{TRANSCRIPT_CUT}{max_seconds // 60} minutes.]"
                    elif len(text) > MAX_TRANSCRIPT_CHARS:
                        note = f"\n{TRANSCRIPT_CUT}{MAX_TRANSCRIPT_CHARS:,} characters.]"
                    return text[: MAX_TRANSCRIPT_CHARS - len(note)] + note  # the note stays

                text = await _to_the_end(_transcribe)
                self._last_heavy_used = time.monotonic()
                return text

    def get_gpu_status(self) -> dict[str, Any]:
        """Return live VRAM and loaded-model telemetry for the Health Dashboard."""
        status: dict[str, Any] = {
            "enabled": settings.enable_local_gpu,
            "cuda_available": False,
            "device_name": "CPU fallback",
            "vram_used_mb": 0,
            "vram_total_mb": 0,
            "loaded_models": [],
        }
        if self._embedder is not None:
            status["loaded_models"].append(settings.embedding_model)
        if self._docling is not None:
            status["loaded_models"].append("docling")
        if self._whisper is not None:
            status["loaded_models"].append(f"faster-whisper:{self._whisper_size or 'medium'}")

        try:
            import torch

            if torch.cuda.is_available():
                status["cuda_available"] = True
                status["device_name"] = torch.cuda.get_device_name(0)
                free_b, total_b = torch.cuda.mem_get_info(0)
                status["vram_total_mb"] = round(total_b / (1024 * 1024))
                status["vram_used_mb"] = round((total_b - free_b) / (1024 * 1024))
        except ImportError:
            pass
        return status

    async def publish_gpu_telemetry(self, redis_client: Any = None) -> bool:
        """Publish local worker GPU status to Redis so FastAPI exposes accurate VRAM/models."""
        client = None
        owned = False
        try:
            client, owned = await self.coordinator._acquire_client(redis_client)
            payload = {
                **self.get_gpu_status(),
                "updated_at": datetime.now(UTC).isoformat(),
            }
            await client.set(GPU_WORKER_TELEMETRY_KEY, json.dumps(payload), ex=120)
            return True
        except Exception:
            return False
        finally:
            if owned and client is not None:
                try:
                    await client.aclose()
                except Exception:
                    pass

    async def get_merged_gpu_status(self, redis_client: Any = None) -> dict[str, Any]:
        """Merge in-process GPU status with fresh ARQ worker telemetry from Redis."""
        status = self.get_gpu_status()
        status["worker_telemetry_fresh"] = False

        client = None
        owned = False
        try:
            client, owned = await self.coordinator._acquire_client(redis_client)
            raw = await client.get(GPU_WORKER_TELEMETRY_KEY)
            if raw:
                worker = json.loads(raw)
                merged_models = list(
                    dict.fromkeys([*status["loaded_models"], *(worker.get("loaded_models") or [])])
                )
                status["loaded_models"] = merged_models
                status["cuda_available"] = bool(
                    status["cuda_available"] or worker.get("cuda_available")
                )
                status["vram_used_mb"] = max(
                    int(status["vram_used_mb"]), int(worker.get("vram_used_mb") or 0)
                )
                status["vram_total_mb"] = max(
                    int(status["vram_total_mb"]), int(worker.get("vram_total_mb") or 0)
                )
                if status["device_name"] == "CPU fallback" and worker.get("device_name"):
                    status["device_name"] = worker["device_name"]
                status["worker_telemetry_fresh"] = True
        except Exception:
            pass
        finally:
            if owned and client is not None:
                try:
                    await client.aclose()
                except Exception:
                    pass

        return status


gpu_manager = LocalGpuManager()
