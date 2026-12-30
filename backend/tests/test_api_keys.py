"""In-app encrypted API key storage, masking, live settings mirror, and read-only connection test."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.main import app
from app.services import api_keys, secret_store


def test_mask_key_hides_middle_and_handles_short_values() -> None:
    assert api_keys.mask_key(None) is None
    assert api_keys.mask_key("   ") is None
    assert api_keys.mask_key("short") == "••••"
    assert api_keys.mask_key("sk-ant-api03-1234567890abcd") == "sk-a••••abcd"


def test_save_apply_and_clear_api_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-ds-env-12345678")
    monkeypatch.setattr(
        api_keys, "_ENV_KEY_DEFAULTS", {"anthropic": None, "deepseek": "sk-ds-env-12345678"}
    )

    initial = api_keys.get_api_keys_status(base=tmp_path)
    assert initial["anthropic"] == {
        "configured": False,
        "source": "none",
        "masked": None,
        "model": settings.claude_model,
    }
    assert initial["deepseek"]["configured"] is True
    assert initial["deepseek"]["source"] == "env"
    assert initial["deepseek"]["masked"] == "sk-d••••5678"

    with pytest.raises(ValueError, match="placeholder"):
        api_keys.save_api_keys({"anthropic": "your_anthropic_api_key_here"}, base=tmp_path)
    with pytest.raises(ValueError, match="Unknown API provider"):
        api_keys.save_api_keys({"openai": "sk-1234567890"}, base=tmp_path)

    saved = api_keys.save_api_keys({"anthropic": "sk-ant-test-99999999"}, base=tmp_path)
    assert saved["anthropic"]["configured"] is True
    assert saved["anthropic"]["source"] == "secret_store"
    assert saved["anthropic"]["masked"] == "sk-a••••9999"
    assert settings.anthropic_api_key == "sk-ant-test-99999999"
    assert secret_store.has_secret("anthropic_api_key", base=tmp_path)

    cleared = api_keys.save_api_keys({"anthropic": None}, base=tmp_path)
    assert cleared["anthropic"]["configured"] is False
    assert cleared["anthropic"]["source"] == "none"
    assert settings.anthropic_api_key is None
    assert not secret_store.has_secret("anthropic_api_key", base=tmp_path)
    assert secret_store.delete_secret("anthropic_api_key", base=tmp_path) is False


async def test_test_api_key_handles_models_errors_and_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-ds-live-1234567890")

    missing = await api_keys.test_api_key("anthropic")
    assert missing["ok"] is False
    assert missing["status_code"] is None
    assert "No API key" in missing["message"]

    captured: list[tuple[str, dict[str, str]]] = []

    class FakeClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, url: str, headers: dict[str, str]) -> httpx.Response:
            captured.append((url, headers))
            req = httpx.Request("GET", url)
            if "anthropic.com" in url:
                if headers.get("x-api-key") == "sk-ant-bad":
                    return httpx.Response(401, json={"error": "invalid"}, request=req)
                return httpx.Response(
                    200, json={"data": [{"id": settings.claude_model}]}, request=req
                )
            return httpx.Response(200, json={"data": [{"id": "deepseek-other"}]}, request=req)

    monkeypatch.setattr(api_keys.httpx, "AsyncClient", FakeClient)

    ok_claude = await api_keys.test_api_key("anthropic", api_key="sk-ant-good-12345")
    assert ok_claude["ok"] is True
    assert ok_claude["model_available"] is True
    assert "available" in ok_claude["message"]

    bad_claude = await api_keys.test_api_key("anthropic", api_key="sk-ant-bad")
    assert bad_claude["ok"] is False
    assert bad_claude["status_code"] == 401
    assert "sk-ant-bad" not in bad_claude["message"]

    mismatch_ds = await api_keys.test_api_key("deepseek")
    assert mismatch_ds["ok"] is True
    assert mismatch_ds["model_available"] is False
    assert "deepseek-other" in mismatch_ds["available_models"]
    assert captured[2][1]["Authorization"] == "Bearer sk-ds-live-1234567890"


async def test_api_keys_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secret_store, "SECRETS_DIR", tmp_path)
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    monkeypatch.setattr(api_keys, "_ENV_KEY_DEFAULTS", {"anthropic": None, "deepseek": None})

    async def no_refresh(refresh: bool = False) -> dict:
        return {}

    monkeypatch.setattr("app.api.routes_system.get_system_check", no_refresh)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as client:
        r_get = await client.get("/api/settings/api-keys")
        assert r_get.status_code == 200
        assert r_get.json()["anthropic"]["configured"] is False

        # Requires X-Solid-Confirm: save header
        r_no_hdr = await client.patch("/api/settings/api-keys", json={"anthropic": "sk-ant-123456"})
        assert r_no_hdr.status_code == 422

        r_bad = await client.patch(
            "/api/settings/api-keys",
            headers={"X-Solid-Confirm": "save"},
            json={"anthropic": "your_anthropic_api_key_here"},
        )
        assert r_bad.status_code == 422

        r_save = await client.patch(
            "/api/settings/api-keys",
            headers={"X-Solid-Confirm": "save"},
            json={"anthropic": "sk-ant-saved-12345678"},
        )
        assert r_save.status_code == 200
        body = r_save.json()
        assert body["anthropic"]["configured"] is True
        assert body["anthropic"]["source"] == "secret_store"
        assert "sk-ant-saved-12345678" not in r_save.text

        r_test = await client.post("/api/settings/api-keys/test", json={"provider": "deepseek"})
        assert r_test.status_code == 200
        assert r_test.json()["ok"] is False


async def test_the_key_is_never_tried_over_plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "deepseek_base_url", "http://api.deepseek.com/v1")

    answer = await api_keys.test_api_key("deepseek", api_key="sk-ds-live-1234567890")

    assert answer["ok"] is False and "https" in answer["message"]
