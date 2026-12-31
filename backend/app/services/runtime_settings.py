"""User-editable runtime overrides for a small whitelist of safety settings.

Values live in the `app_settings` table so every process (API, ARQ worker) sees the same
value. Anything not overridden falls back to `.env` / `config.py`.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models_system import AppSetting
from app.services.api_keys import apply_stored_api_keys


@dataclass(frozen=True)
class RuntimeKey:
    kind: type
    minimum: float | None
    maximum: float | None
    description: str


# Hard bounds so the UI can never disable the spend guard or thrash the GPU.
RUNTIME_KEYS: dict[str, RuntimeKey] = {
    "daily_api_spend_cap_usd": RuntimeKey(float, 0.0, 50.0, "Daily cloud LLM spend cap (USD)"),
    "gpu_idle_unload_seconds": RuntimeKey(
        int, 30, 3600, "Idle seconds before heavy GPU models unload"
    ),
    "private_categories_stay_local": RuntimeKey(
        bool,
        None,
        None,
        "Files in private categories (Finance, Identity, Health) stay on this computer",
    ),
    "enable_local_gpu": RuntimeKey(
        bool,
        None,
        None,
        "Use local GPU (embeddings, OCR, Whisper, Ollama VLM); turn off for CPU + Cloud API mode",
    ),
}


# Snapshot of the `.env` values at import, so a reset restores them exactly.
_ENV_DEFAULTS: dict[str, Any] = {key: getattr(settings, key) for key in RUNTIME_KEYS}


class RuntimeSettingError(ValueError):
    """Raised for unknown keys or out-of-range values."""


def validate_runtime_value(key: str, value: Any) -> float | int | bool:
    spec = RUNTIME_KEYS.get(key)
    if spec is None:
        raise RuntimeSettingError(f"'{key}' is not an editable setting.")
    if spec.kind is bool:
        if not isinstance(value, bool):
            raise RuntimeSettingError(f"'{key}' must be true or false.")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeSettingError(f"'{key}' must be a number.")
    if not math.isfinite(value):
        raise RuntimeSettingError(f"'{key}' must be a number.")
    if spec.kind is int and float(value) != int(value):
        raise RuntimeSettingError(f"'{key}' must be a whole number.")
    coerced = spec.kind(value)
    assert spec.minimum is not None and spec.maximum is not None
    if not spec.minimum <= coerced <= spec.maximum:
        raise RuntimeSettingError(f"'{key}' must be between {spec.minimum:g} and {spec.maximum:g}.")
    return coerced


async def get_overrides(db: AsyncSession) -> dict[str, Any]:
    rows = (await db.scalars(select(AppSetting).where(AppSetting.key.in_(RUNTIME_KEYS)))).all()
    return {row.key: row.value for row in rows}


async def get_effective_settings(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """Current value, `.env` default, bounds and whether it is overridden, per editable key."""
    overrides = await get_overrides(db)
    out: dict[str, dict[str, Any]] = {}
    for key, spec in RUNTIME_KEYS.items():
        default = _ENV_DEFAULTS[key]
        out[key] = {
            "value": overrides.get(key, default),
            "default": default,
            "overridden": key in overrides,
            "min": spec.minimum,
            "max": spec.maximum,
            "description": spec.description,
        }
    return out


async def get_runtime_value(db: AsyncSession, key: str) -> Any:
    overrides = await get_overrides(db)
    return overrides.get(key, _ENV_DEFAULTS[key])


async def update_runtime_settings(
    db: AsyncSession, changes: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Validate and persist changes; a value of None resets the key to its `.env` default."""
    validated: dict[str, Any] = {}
    for key, value in changes.items():
        if key not in RUNTIME_KEYS:
            raise RuntimeSettingError(f"'{key}' is not an editable setting.")
        validated[key] = None if value is None else validate_runtime_value(key, value)

    for key, value in validated.items():
        row = await db.get(AppSetting, key)
        if value is None:
            if row is not None:
                await db.delete(row)
        elif row is None:
            db.add(AppSetting(key=key, value=value))
        else:
            row.value = value
    await db.commit()
    await apply_overrides_to_process(db)
    return await get_effective_settings(db)


async def apply_overrides_to_process(db: AsyncSession) -> None:
    """Mirror DB overrides and saved API keys onto this process's `settings`."""
    overrides = await get_overrides(db)
    for key in RUNTIME_KEYS:
        if key in overrides:
            setattr(settings, key, overrides[key])
        else:
            setattr(settings, key, _ENV_DEFAULTS[key])
    await asyncio.to_thread(apply_stored_api_keys)
