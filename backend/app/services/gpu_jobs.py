"""AI & GPU Pipeline: ARQ job visibility, a pause switch for GPU work, and local VLM load/evict."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from arq import create_pool
from arq.connections import RedisSettings
from arq.jobs import Job
from redis.asyncio import Redis

from app.config import settings
from app.services import local_ai
from app.workers.gpu_service import gpu_manager

GPU_QUEUE_PAUSED_KEY = "solid_engine:gpu:queue_paused"
GPU_JOB_FUNCTIONS = {"extract_and_embed_job", "backfill_pending_assets_job", "classify_asset_job"}


class GpuActionError(RuntimeError):
    """A GPU/VLM action could not be completed (Ollama or Redis unreachable, lock busy...)."""


def _as_bool(raw: Any) -> bool:
    if isinstance(raw, bytes):
        raw = raw.decode()
    return str(raw or "") == "1"


async def is_gpu_queue_paused(redis_client: Any = None) -> bool:
    """True when the user paused background GPU work. Fails open (not paused) if Redis is down."""
    client = redis_client or Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        return _as_bool(await client.get(GPU_QUEUE_PAUSED_KEY))
    except Exception:
        return False
    finally:
        if redis_client is None:
            await client.aclose()


async def set_gpu_queue_paused(paused: bool) -> bool:
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        if paused:
            await client.set(GPU_QUEUE_PAUSED_KEY, "1")
        else:
            await client.delete(GPU_QUEUE_PAUSED_KEY)
        return paused
    except Exception as exc:
        raise GpuActionError(f"Redis is unreachable: {exc}") from exc
    finally:
        await client.aclose()


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _short_args(args: tuple | list) -> list[str]:
    return [str(a)[:120] for a in args]


async def list_gpu_jobs(limit: int = 25) -> dict[str, Any]:
    """Queued, running and recently finished GPU-related ARQ jobs."""
    try:
        pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    except Exception as exc:
        return {
            "available": False,
            "error": f"Redis is unreachable: {exc}",
            "queued": [],
            "running": [],
            "recent": [],
        }
    try:
        queued = [
            {
                "job_id": j.job_id,
                "function": j.function,
                "args": _short_args(j.args),
                "enqueued_at": _iso(j.enqueue_time),
            }
            for j in await pool.queued_jobs()
            if j.function in GPU_JOB_FUNCTIONS
        ]

        running: list[dict[str, Any]] = []
        for key in await pool.keys("arq:in-progress:*"):
            job_id = (key.decode() if isinstance(key, bytes) else key).split(":", 2)[-1]
            info = await Job(job_id, pool).info()
            if info and info.function in GPU_JOB_FUNCTIONS:
                running.append(
                    {
                        "job_id": job_id,
                        "function": info.function,
                        "args": _short_args(info.args),
                        "enqueued_at": _iso(info.enqueue_time),
                    }
                )

        results = [r for r in await pool.all_job_results() if r.function in GPU_JOB_FUNCTIONS]
        results.sort(key=lambda r: r.finish_time, reverse=True)
        recent = [
            {
                "job_id": r.job_id,
                "function": r.function,
                "args": _short_args(r.args),
                "success": r.success,
                "status": (r.result or {}).get("status") if isinstance(r.result, dict) else None,
                "started_at": _iso(r.start_time),
                "finished_at": _iso(r.finish_time),
                "duration_ms": int((r.finish_time - r.start_time).total_seconds() * 1000),
            }
            for r in results[:limit]
        ]
        return {
            "available": True,
            "paused": await is_gpu_queue_paused(),
            "queued": queued[:limit],
            "running": running,
            "recent": recent,
        }
    finally:
        await pool.aclose()


def _matches_model(entry: dict[str, Any], model: str) -> bool:
    names = {entry.get("name"), entry.get("model")}
    return model in names or f"{model}:latest" in names


async def get_vlm_status() -> dict[str, Any]:
    """Whether the active local AI model is resident in Ollama (`/api/ps`) and its VRAM usage."""
    base = settings.ollama_base_url.rstrip("/")
    model = await local_ai.current_model()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{base}/api/ps")
            resp.raise_for_status()
            models = resp.json().get("models") or []
    except Exception as exc:
        return {
            "reachable": False,
            "model": model,
            "loaded": False,
            "error": str(exc)[:200],
        }
    match = next((m for m in models if _matches_model(m, model)), None)
    return {
        "reachable": True,
        "model": model,
        "loaded": match is not None,
        "size_vram_bytes": int(match.get("size_vram") or 0) if match else 0,
        "expires_at": match.get("expires_at") if match else None,
    }


async def load_vlm() -> dict[str, Any]:
    """Warm the active local AI model in Ollama under the shared heavy lock."""
    if not settings.enable_local_gpu:
        raise GpuActionError("Local AI is disabled (ENABLE_LOCAL_GPU=false).")
    base = settings.ollama_base_url.rstrip("/")
    model = await local_ai.current_model()
    async with gpu_manager.coordinator.heavy_lock(
        priority="interactive", ttl_seconds=180, wait_timeout=20.0
    ):
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                resp = await client.post(
                    f"{base}/api/generate",
                    json={
                        "model": model,
                        "keep_alive": settings.local_vlm_keep_alive,
                    },
                )
                resp.raise_for_status()
        except Exception as exc:
            raise GpuActionError(f"Ollama could not load {model}: {exc}") from exc
    return await get_vlm_status()


async def evict_vlm() -> dict[str, Any]:
    """Unload the active local AI model from memory/VRAM immediately (Ollama keep_alive=0)."""
    base = settings.ollama_base_url.rstrip("/")
    model = await local_ai.current_model()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{base}/api/generate", json={"model": model, "keep_alive": 0})
            resp.raise_for_status()
    except Exception as exc:
        raise GpuActionError(f"Ollama could not unload {model}: {exc}") from exc
    return await get_vlm_status()
