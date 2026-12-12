"""System check: each module's level follows what the computer has."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest

from app.db.session import get_db
from app.main import app
from app.services import system_check
from app.services.system_check import SystemProfile, assess_modules, graphics_note

# A laptop like the one this was built on: no add-ons, no keys, no NVIDIA card.
BARE = SystemProfile(
    os_name="Windows 11",
    cpu_threads=8,
    ram_gb=15.0,
    gpu_name="AMD Radeon(TM) Graphics",
)

EVERYTHING = replace(
    BARE,
    gpu_name="NVIDIA GeForce RTX 3070 Ti",
    nvidia_vram_gb=8.0,
    cuda_ready=True,
    packages=frozenset(system_check.OPTIONAL_PACKAGES),
    tools=frozenset(system_check.OPTIONAL_TOOLS),
    ollama_running=True,
    ollama_model_ready=True,
    cloud_keys=frozenset({"deepseek", "claude"}),
    backup_target=True,
    restic_repository=True,
)


def _levels(profile: SystemProfile) -> dict[str, str]:
    return {m.key: m.level for m in assess_modules(profile)}


def test_bare_computer_still_runs_every_core_module() -> None:
    assert _levels(BARE) == {
        "reading": "reduced",
        "media": "off",
        "search": "reduced",
        "sorting": "reduced",
        "duplicates": "reduced",
        "chat": "reduced",
        "expiry": "reduced",
        "backups": "off",
        "vault": "full",
        "cloud": "off",
        "database": "full",
    }
    for module in assess_modules(BARE):
        assert module.now
        if module.level != "full":
            assert module.why and module.improve


def test_fully_equipped_computer_runs_everything_at_full() -> None:
    assert set(_levels(EVERYTHING).values()) == {"full"}
    assert all(not m.why and not m.improve for m in assess_modules(EVERYTHING))


def test_switching_local_ai_off_lowers_the_modules_that_use_it() -> None:
    levels = _levels(replace(EVERYTHING, local_ai_on=False))
    assert levels["search"] == "reduced"
    assert levels["reading"] == "reduced"
    assert levels["media"] == "off"
    assert levels["vault"] == "full"


def test_private_files_never_use_cloud_ai() -> None:
    cloud_only = replace(BARE, cloud_keys=frozenset({"deepseek"}))
    sorting = next(m for m in assess_modules(cloud_only) if m.key == "sorting")
    assert sorting.level == "reduced"
    assert "Normal files: cloud AI. Private files: simple guesses" in sorting.now
    assert "never go to the cloud" in sorting.now


def test_built_in_windows_reader_makes_reading_full() -> None:
    reading = next(
        m
        for m in assess_modules(replace(BARE, ocr_readers=frozenset({"windows_ocr"})))
        if m.key == "reading"
    )
    assert reading.level == "full"
    assert "Windows' built-in text reader" in reading.now
    bare_reading = next(m for m in assess_modules(BARE) if m.key == "reading")
    assert "read automatically once a reader is available" in bare_reading.now


def test_graphics_note_explains_why_a_card_is_not_used() -> None:
    assert "only NVIDIA" in graphics_note(BARE)
    assert "add-on" in graphics_note(replace(BARE, gpu_name="NVIDIA RTX", nvidia_vram_gb=8.0))
    assert "used for local AI" in graphics_note(EVERYTHING)
    assert "processor" in graphics_note(replace(BARE, gpu_name=None))


async def test_route_caches_the_check_until_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def fake_detect() -> SystemProfile:
        nonlocal calls
        calls += 1
        return BARE

    monkeypatch.setattr(system_check, "detect_profile", fake_detect)
    monkeypatch.setattr(system_check, "_cache", {})

    class ThreeWaitingFiles:
        async def scalar(self, _query: object) -> int:
            return 3

    async def fake_db() -> AsyncIterator[ThreeWaitingFiles]:
        yield ThreeWaitingFiles()  # the page also counts scans waiting for a reader

    monkeypatch.setitem(app.dependency_overrides, get_db, fake_db)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = (await client.get("/api/system/check")).json()
        await client.get("/api/system/check")
        assert calls == 1
        await client.get("/api/system/check", params={"refresh": "true"})
        assert calls == 2

    assert first["waiting_to_read"] == 3
    assert first["computer"]["graphics"] == "AMD Radeon(TM) Graphics"
    assert {m["key"]: m["level"] for m in first["modules"]}["media"] == "off"
    found = {item["label"]: item["found"] for item in first["found"]}
    assert found["Docker (optional database runtime)"] is False
