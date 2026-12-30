"""Encrypted local API key storage and zero-cost connection testing.

Keys saved from the UI are encrypted with Windows DPAPI (or 0600 file on POSIX)
via ``secret_store`` and mirrored onto ``app.config.settings`` in both the API
and ARQ worker processes without writing secrets to PostgreSQL or logs.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from app.config import is_https, settings
from app.services.secret_store import SecretStoreError, delete_secret, read_secret, store_secret

logger = logging.getLogger("solid_engine.api_keys")

# provider -> (settings attribute, secret_store name)
PROVIDERS: dict[str, tuple[str, str]] = {
    "anthropic": ("anthropic_api_key", "anthropic_api_key"),
    "deepseek": ("deepseek_api_key", "deepseek_api_key"),
}
_ENV_KEY_DEFAULTS: dict[str, str | None] = {
    provider: getattr(settings, attr) for provider, (attr, _) in PROVIDERS.items()
}


def is_placeholder(value: str) -> bool:
    cleaned = value.strip()
    return cleaned.startswith("your_") and cleaned.endswith("_here")


def mask_key(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    if len(cleaned) < 10:
        return "••••"
    return f"{cleaned[:4]}••••{cleaned[-4:]}"


def _model_for(provider: str) -> str:
    return settings.claude_model if provider == "anthropic" else settings.deepseek_model


def _read_stored(secret_name: str, *, base: Path | None = None) -> str | None:
    try:
        stored = read_secret(secret_name, base=base)
    except SecretStoreError as exc:
        logger.warning("Could not read stored secret %s: %s", secret_name, exc)
        return None
    cleaned = (stored or "").strip()
    return cleaned or None


def apply_stored_api_keys(*, base: Path | None = None) -> None:
    """Mirror saved DPAPI/0600 API keys (else .env defaults) onto ``settings``."""
    for provider, (attr, secret_name) in PROVIDERS.items():
        stored = _read_stored(secret_name, base=base)
        effective = stored if stored is not None else _ENV_KEY_DEFAULTS[provider]
        setattr(settings, attr, effective)


def get_api_keys_status(*, base: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return masked status per provider without ever exposing raw keys."""
    out: dict[str, dict[str, Any]] = {}
    for provider, (attr, secret_name) in PROVIDERS.items():
        stored = _read_stored(secret_name, base=base)
        if stored is not None:
            effective: str | None = stored
            source = "secret_store"
        else:
            env_val = (getattr(settings, attr) or "").strip() or None
            effective = env_val
            source = "env" if env_val else "none"
        out[provider] = {
            "configured": bool(effective),
            "source": source,
            "masked": mask_key(effective),
            "model": _model_for(provider),
        }
    return out


def save_api_keys(
    changes: dict[str, str | None], *, base: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Validate, encrypt/delete, and live-apply API key changes."""
    for provider, raw in changes.items():
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown API provider: {provider}")
        if raw is None:
            continue
        cleaned = raw.strip()
        if cleaned and is_placeholder(cleaned):
            raise ValueError(
                "Please enter a real API key rather than the .env.example placeholder."
            )

    for provider, raw in changes.items():
        _, secret_name = PROVIDERS[provider]
        cleaned = (raw or "").strip()
        if not cleaned:
            delete_secret(secret_name, base=base)
        else:
            store_secret(secret_name, cleaned, base=base)

    apply_stored_api_keys(base=base)
    return get_api_keys_status(base=base)


async def test_api_key(provider: str, *, api_key: str | None = None) -> dict[str, Any]:
    """Run a $0.00 read-only GET /models check for the chosen provider."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown API provider: {provider}")

    attr, _ = PROVIDERS[provider]
    configured_model = _model_for(provider)
    candidate = (api_key or "").strip() if api_key is not None else ""
    if not candidate:
        candidate = (getattr(settings, attr) or "").strip()

    if not candidate or is_placeholder(candidate):
        return {
            "ok": False,
            "provider": provider,
            "status_code": None,
            "configured_model": configured_model,
            "model_available": None,
            "available_models": [],
            "message": "No API key is configured for this provider.",
        }

    if provider == "anthropic":
        url = "https://api.anthropic.com/v1/models"
        headers = {"x-api-key": candidate, "anthropic-version": "2023-06-01"}
    elif not is_https(settings.deepseek_base_url):
        return {
            "ok": False,
            "provider": provider,
            "status_code": None,
            "configured_model": configured_model,
            "model_available": None,
            "available_models": [],
            "message": "DEEPSEEK_BASE_URL must start with https://, so the key was not sent.",
        }
    else:
        url = f"{settings.deepseek_base_url.rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {candidate}"}

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "provider": provider,
            "status_code": None,
            "configured_model": configured_model,
            "model_available": None,
            "available_models": [],
            "message": f"Connection error: {type(exc).__name__}",
        }

    if resp.status_code != 200:
        return {
            "ok": False,
            "provider": provider,
            "status_code": resp.status_code,
            "configured_model": configured_model,
            "model_available": None,
            "available_models": [],
            "message": f"Provider returned HTTP {resp.status_code}. Check that the key is valid.",
        }

    try:
        payload = resp.json()
        raw_ids = [m.get("id") for m in (payload.get("data") or []) if isinstance(m, dict)]
        models = [str(m) for m in raw_ids if m]
    except Exception:
        models = []

    model_available = configured_model in models if models else None
    msg = (
        f"Connected. Model {configured_model} is available."
        if model_available is True
        else (
            f"Connected, though {configured_model} was not listed in /models ({', '.join(models[:5])})."
            if model_available is False
            else "Connected (HTTP 200)."
        )
    )
    return {
        "ok": True,
        "provider": provider,
        "status_code": 200,
        "configured_model": configured_model,
        "model_available": model_available,
        "available_models": models[:10],
        "message": msg,
    }
