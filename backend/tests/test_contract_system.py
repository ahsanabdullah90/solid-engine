"""The System Check and add-on answers match their response models."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest
from contract import assert_answer
from pydantic import ValidationError

from app.db.session import create_tables_dev, engine
from app.main import app
from app.modules.system_check import addons
from app.modules.system_check.check import SWITCH_OF, SystemProfile, build_report, with_switched_off
from app.modules.system_check.routes import AddonStatus, SystemCheckReport

# A computer with nothing extra, as on a new install, and one with everything found.
BARE = SystemProfile(os_name="Windows 11", cpu_threads=4, ram_gb=8.0)
FULL = replace(
    BARE,
    ram_gb=64.0,
    gpu_name="NVIDIA test card",
    nvidia_vram_gb=8.0,
    ollama_running=True,
    ollama_model_ready=True,
    cloud_keys=frozenset({"deepseek", "claude"}),
    backup_target=True,
    cloud_sync_folders=("OneDrive",),
    data_synced_by="OneDrive",
    models_mb=463.7,
)
COUNTS = {"search_index": {"model": None, "ready": 0, "total": 0}} | {
    "waiting_to_read": 0,
    "waiting_to_transcribe": 0,
}


@pytest.mark.parametrize("profile", [BARE, FULL], ids=["bare", "full"])
def test_the_report(profile: SystemProfile) -> None:
    assert_answer(SystemCheckReport, build_report(profile) | COUNTS)


@pytest.mark.parametrize("off", [set(SWITCH_OF.values()), None], ids=["all off", "unreadable"])
def test_the_report_with_features_switched_off(off: set[str] | None) -> None:
    report = with_switched_off(build_report(FULL), off)
    assert_answer(SystemCheckReport, report | COUNTS)
    # A renamed entry would otherwise quietly stop following its switch.
    levels = {m["key"]: m["level"] for m in report["modules"]}
    assert {key: levels.get(key) for key in SWITCH_OF} == dict.fromkeys(SWITCH_OF, "off")


def test_the_check_is_strict() -> None:
    report = build_report(BARE) | COUNTS
    with pytest.raises(AssertionError, match=r"SystemCheckReport\.computer\.colour"):
        assert_answer(SystemCheckReport, report | {"computer": report["computer"] | {"colour": 1}})
    with pytest.raises(ValidationError):
        assert_answer(SystemCheckReport, report | {"waiting_to_read": "0"})


@pytest.mark.parametrize("key", list(addons.LABELS))
def test_every_addon(key: str) -> None:
    assert_answer(AddonStatus, addons.describe(key))


@pytest.mark.parametrize(
    ("state", "step", "error"),
    [("installing", "Starting...", None), ("done", "Installed.", None), ("failed", "", "offline")],
)
def test_an_addon_while_and_after_installing(
    monkeypatch: pytest.MonkeyPatch, state: str, step: str, error: str | None
) -> None:
    monkeypatch.setitem(addons._state, "search", {"state": state, "step": step, "error": error})
    assert_answer(AddonStatus, addons.describe("search"))


@pytest.fixture
async def database() -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await create_tables_dev()
    yield
    await engine.dispose()  # this test's event loop closes: leave no connection behind for the next


@pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1", reason="needs a disposable PostgreSQL (RUN_DB_TESTS=1)"
)
async def test_the_route_on_this_computer(database: None) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
        response = await client.get("/api/system/check?refresh=true")
    assert response.status_code == 200
    assert_answer(SystemCheckReport, response.json())
