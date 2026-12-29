"""System check: each module's level follows what the computer has."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.db.session import get_db
from app.main import app
from app.modules.system_check import check as system_check
from app.modules.system_check.check import SystemProfile, assess_modules, graphics_note

# A laptop like the one this was built on: no add-ons, no keys, no NVIDIA card.
BARE = SystemProfile(
    os_name="Windows 11",
    cpu_threads=8,
    ram_gb=15.0,
    gpu_name="AMD Radeon(TM) Graphics",
)

EVERYTHING = replace(
    BARE,
    gpu_name="NVIDIA Test GPU",
    nvidia_vram_gb=8.0,
    cuda_ready=True,
    packages=frozenset(system_check.OPTIONAL_PACKAGES),
    tools=frozenset(system_check.OPTIONAL_TOOLS),
    ollama_running=True,
    ollama_model_ready=True,
    cloud_keys=frozenset({"deepseek", "claude"}),
    backup_target=True,
    restic_repository=True,
    speech_model_ready=True,
    big_search_ready=True,
    scan_models_ready=True,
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
    assert "Normal files: cloud AI. Private files: quick guess" in sorting.now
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


def test_search_offers_the_small_model_then_searches_by_meaning() -> None:
    def search(profile: SystemProfile) -> system_check.ModuleStatus:
        return next(m for m in assess_modules(profile) if m.key == "search")

    bare = search(BARE)
    assert bare.level == "reduced" and bare.addon == "search"
    assert "Keyword search only" in bare.now
    assert "about 160 MB" in bare.improve[0]  # add-on 25 MB + model 135 MB
    assert "about 135 MB" in search(replace(BARE, search_runtime_ready=True)).improve[0]

    small = search(replace(BARE, search_runtime_ready=True, search_model_ready=True))
    assert small.level == "full" and small.addon is None
    assert "small multilingual model on the processor" in small.now
    assert "graphics card" in search(EVERYTHING).now
    switched_off = search(replace(BARE, local_ai_on=False, search_model_ready=True))
    assert switched_off.level == "reduced" and switched_off.addon is None


def test_an_add_on_without_its_models_is_not_counted_as_ready() -> None:
    def module(profile: SystemProfile, key: str) -> system_check.ModuleStatus:
        return next(m for m in assess_modules(profile) if m.key == key)

    no_models = replace(EVERYTHING, big_search_ready=False, scan_models_ready=False)

    reading = module(no_models, "reading")
    assert reading.level == "reduced" and reading.addon == "gpu"
    assert "Docling" not in reading.now
    assert reading.why == "The GPU add-on's scan-reading models are missing."
    search = module(no_models, "search")
    assert search.level == "reduced" and search.addon == "gpu"
    assert search.now == "Keyword search only (file names and text)."
    assert "about 2.3 GB" in search.improve[0]
    assert "by shared words" in module(no_models, "duplicates").now
    small = module(replace(no_models, search_model_ready=True), "search")
    assert small.level == "reduced" and "small multilingual model" in small.now

    # Without a card the small model is still the thing to get.
    no_card = replace(no_models, cuda_ready=False)
    assert module(no_card, "search").addon == "search"


def test_audio_offers_install_then_transcribes_on_the_processor() -> None:
    def media(profile: SystemProfile) -> system_check.ModuleStatus:
        return next(m for m in assess_modules(profile) if m.key == "media")

    bare = media(BARE)
    assert bare.level == "off" and bare.addon == "transcription"
    assert "about 566 MB" in bare.improve[0]  # add-on 80 MB + small model 486 MB (15 GB memory)
    no_model = media(replace(BARE, packages=frozenset({"faster_whisper"})))
    assert no_model.why == "The small speech model is not downloaded."
    assert "about 486 MB" in no_model.improve[0]
    model_only = media(replace(BARE, speech_model_ready=True))
    assert "about 80 MB" in model_only.improve[0]  # the model is already downloaded

    ready = media(replace(BARE, packages=frozenset({"faster_whisper"}), speech_model_ready=True))
    assert ready.level == "full" and ready.addon is None
    assert "small model" in ready.now and "first 30 minutes" in ready.now
    assert "medium model" in media(EVERYTHING).now

    switched_off = media(replace(BARE, local_ai_on=False))
    assert switched_off.addon is None and "Switch on Local AI" in switched_off.improve[0]


def test_transcriber_with_a_wrong_audio_library_counts_as_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(system_check, "package_ready", lambda: False)
    assert "faster_whisper" not in system_check.installed_packages()
    monkeypatch.setattr(system_check, "package_ready", lambda: True)
    assert "faster_whisper" in system_check.installed_packages()


def test_models_are_kept_in_the_app_folder(tmp_path: Path) -> None:
    from app.config import REPO_ROOT, models_hub_dir

    assert models_hub_dir().is_relative_to(REPO_ROOT / ".solid_models")
    assert os.environ["HF_HOME"] == str(REPO_ROOT / ".solid_models" / "huggingface")
    (tmp_path / "hub").mkdir()
    (tmp_path / "hub" / "model.bin").write_bytes(b"x" * 1024 * 1024 * 3)
    assert system_check.folder_mb(tmp_path) == 3.0
    assert system_check.folder_mb(tmp_path / "missing") == 0.0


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

    class Rows:
        def all(self) -> list[tuple[str, int]]:
            return [("waiting_ocr", 3), ("waiting_transcript", 2)]

    class ThreeWaitingFiles:
        async def execute(self, _query: object) -> Rows:
            return Rows()

        async def scalar(self, _query: object) -> int:
            return 12  # files in the library

        async def get(self, *_: object, **__: object) -> None:
            return None  # no feature is switched off

    async def fake_db() -> AsyncIterator[ThreeWaitingFiles]:
        yield ThreeWaitingFiles()  # the page also counts scans waiting for a reader

    monkeypatch.setitem(app.dependency_overrides, get_db, fake_db)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as client:
        first = (await client.get("/api/system/check")).json()
        await client.get("/api/system/check")
        assert calls == 1
        await client.get("/api/system/check", params={"refresh": "true"})
        assert calls == 2

    assert first["waiting_to_read"] == 3
    assert first["waiting_to_transcribe"] == 2
    assert first["search_index"] == {"model": None, "ready": 0, "total": 12}
    assert first["computer"]["graphics"] == "AMD Radeon(TM) Graphics"
    assert first["models"]["folder"].endswith(".solid_models")
    assert {m["key"]: m["level"] for m in first["modules"]}["media"] == "off"
    found = {item["label"]: item["found"] for item in first["found"]}
    assert "Docker (optional database runtime)" not in found
    assert first["recommendations"]
    assert first["computer"]["gpu_addon_recommended"] is False


def test_chat_text_follows_what_is_available() -> None:
    def chat(profile: SystemProfile) -> system_check.ModuleStatus:
        return next(m for m in assess_modules(profile) if m.key == "chat")

    bare = chat(BARE)
    assert bare.level == "reduced"
    assert "Private projects: shows the best-matching passages (no AI)." in bare.now
    assert "Other projects: best-matching passages (no AI)." in bare.now

    full = chat(EVERYTHING)
    assert full.level == "full"
    assert "Private projects: local AI answers." in full.now
    assert "cloud AI (Claude Haiku, then DeepSeek) | local AI | best-matching passages" in full.now

    claude_only = chat(replace(BARE, cloud_keys=frozenset({"claude"})))
    assert "Other projects: cloud AI (Claude Haiku) | best-matching passages" in claude_only.now


def test_expiry_levels_follow_claude_key_and_local_ai() -> None:
    def expiry(profile: SystemProfile) -> system_check.ModuleStatus:
        return next(m for m in assess_modules(profile) if m.key == "expiry")

    bare = expiry(BARE)
    assert bare.level == "reduced"
    assert "Dates written in the text: always" in bare.now
    assert "AI reading: not available" in bare.now

    claude_only = expiry(replace(BARE, cloud_keys=frozenset({"claude"})))
    assert claude_only.level == "reduced"
    assert "Claude Haiku for normal files" in claude_only.now
    assert claude_only.addon == "local_ai"

    local_only = expiry(replace(EVERYTHING, cloud_keys=frozenset()))
    assert local_only.level == "reduced"
    assert "local AI for private files and scans" in local_only.now
    assert "Claude API key" in " ".join(local_only.improve)

    full = expiry(EVERYTHING)
    assert full.level == "full"
    assert "Claude Haiku for normal files | local AI for private files and scans" in full.now


def _module(profile: SystemProfile, key: str) -> system_check.ModuleStatus:
    return next(m for m in assess_modules(profile) if m.key == key)


def test_backups_follow_place_and_restic() -> None:
    off = _module(BARE, "backups")
    assert off.level == "off" and "Choose a backup folder on the Backups page" in off.improve[0]

    copy_only = _module(replace(BARE, backup_target=True, tools=frozenset({"robocopy"})), "backups")
    assert copy_only.level == "reduced" and copy_only.addon == "restic"
    assert "latest version" in copy_only.why and "latest version" in copy_only.now

    installed = _module(
        replace(BARE, backup_target=True, tools=frozenset({"robocopy", "restic"})), "backups"
    )
    assert installed.addon is None and "Backups page" in installed.improve[0]

    full = _module(
        replace(
            BARE,
            backup_target=True,
            restic_repository=True,
            tools=frozenset({"robocopy", "restic"}),
        ),
        "backups",
    )
    assert full.level == "full"

    cloud = _module(
        replace(BARE, backup_target=True, backup_cloud=True, tools=frozenset({"robocopy"})),
        "backups",
    )
    assert cloud.level == "off" and "without encryption" in cloud.now


def test_cloud_falls_back_to_a_sync_folder_then_off() -> None:
    rclone = _module(replace(BARE, tools=frozenset({"rclone"})), "cloud")
    assert rclone.level == "full"
    folder = _module(replace(BARE, cloud_sync_folders=("OneDrive",)), "cloud")
    assert folder.level == "reduced" and folder.addon == "rclone"
    assert "OneDrive uploads it" in folder.now
    neither = _module(BARE, "cloud")
    assert neither.level == "off" and neither.addon == "rclone" and neither.why


def test_vault_is_always_full() -> None:
    assert _module(BARE, "vault").level == "full"
    assert "7z" in system_check.OPTIONAL_TOOLS and "winget" in system_check.OPTIONAL_TOOLS


def test_recommendations_adapt_to_hardware_and_setup() -> None:
    bare_recs = system_check.build_recommendations(BARE)
    assert [r["id"] for r in bare_recs] == ["search", "api_keys", "backups"]

    nvidia_no_cuda = replace(
        BARE,
        gpu_name="NVIDIA Test GPU",
        nvidia_vram_gb=8.0,
        cuda_ready=False,
        cloud_keys=frozenset({"claude"}),
    )
    nvidia_recs = system_check.build_recommendations(nvidia_no_cuda)
    assert [r["id"] for r in nvidia_recs] == ["gpu", "backups"]
    assert nvidia_recs[0]["addon"] == "gpu"

    assert system_check.build_recommendations(EVERYTHING) == []


def test_gpu_addon_describe_and_nvidia_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.system_check import addons
    from app.services import model_store

    monkeypatch.setattr(addons, "_cuda_torch_ready", lambda: False)
    monkeypatch.setattr(addons, "_gpu_extras_ready", lambda: False)
    monkeypatch.setattr(model_store, "search_ready", lambda: False)
    monkeypatch.setattr(model_store, "scan_ready", lambda: False)
    desc = addons.describe("gpu")
    assert desc["ready"] is False
    packages = addons.GPU_TORCH_MB + addons.GPU_EXTRAS_MB
    assert desc["download_mb"] == packages + model_store.SEARCH_MB + model_store.SCAN_MB

    monkeypatch.setattr(addons.shutil, "which", lambda _name: None)
    with pytest.raises(RuntimeError, match="No NVIDIA graphics card"):
        addons._install_cuda_torch()
