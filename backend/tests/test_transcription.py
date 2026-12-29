"""Transcription: model choice, the processor time limit, and installing only on request."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.main import app
from app.modules.system_check import addons
from app.services import transcription
from app.workers.gpu_service import LocalGpuManager


@pytest.mark.parametrize(
    ("nvidia", "ram", "model"),
    [(True, 4.0, "medium"), (False, 15.3, "small"), (False, 8.0, "small"), (False, 6.0, "base")],
)
def test_model_follows_the_computer(nvidia: bool, ram: float, model: str) -> None:
    assert transcription.choose_model(nvidia, ram) == model


class FakeWhisper:
    """Yields one segment per minute and records how many were decoded."""

    def __init__(self, minutes: int) -> None:
        self.minutes, self.decoded = minutes, 0

    def transcribe(self, path: str, **_: object) -> tuple[object, None]:
        def segments():  # lazy, like faster-whisper
            for minute in range(self.minutes):
                self.decoded += 1
                yield SimpleNamespace(start=minute * 60.0, text=f" minute {minute} ")

        return segments(), None


async def test_processor_stops_after_the_time_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = LocalGpuManager()
    whisper = FakeWhisper(minutes=90)
    monkeypatch.setattr(manager, "_load_whisper", lambda size: whisper)
    audio = tmp_path / "talk.mp3"
    audio.write_bytes(b"x")

    text = await manager.run_whisper_transcription(audio, model_size="small", max_seconds=30 * 60)
    assert text.startswith("minute 0 minute 1")
    assert "minute 29" in text and "minute 30" not in text
    assert text.endswith("[Transcript of the first 30 minutes.]")
    assert whisper.decoded == 31  # stopped decoding, not just trimmed

    whole = await manager.run_whisper_transcription(audio, model_size="small")
    assert "minute 89" in whole and "first 30 minutes" not in whole


async def test_transcribe_waits_without_a_model_and_reports_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transcription, "transcriber_ready", lambda: False)
    assert (await transcription.transcribe("a.mp3")).source == transcription.SOURCE_WAITING

    from app.workers import gpu_service

    async def broken(*_: object, **__: object) -> str:
        raise RuntimeError("unreadable audio")

    monkeypatch.setattr(transcription, "transcriber_ready", lambda: True)
    monkeypatch.setattr(gpu_service.gpu_manager, "run_whisper_transcription", broken)
    assert (await transcription.transcribe("a.mp3")).source == transcription.SOURCE_FAILED


async def test_install_downloads_only_what_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    have = {"package": False, "model": False}
    done: list[str] = []
    monkeypatch.setattr(transcription, "model_for_this_computer", lambda: "small")
    monkeypatch.setattr(transcription, "package_ready", lambda: have["package"])
    monkeypatch.setattr(transcription, "model_ready", lambda size: have["model"])

    def fake_pip(requirements: list[str], **_: object) -> None:
        done.extend(requirements)
        have["package"] = True

    def fake_download(size: str) -> None:
        done.append(size)
        have["model"] = True

    async def no_refresh(refresh: bool = False) -> dict:
        return {}

    monkeypatch.setattr(addons, "_pip_install", fake_pip)
    monkeypatch.setattr(transcription, "download_model", fake_download)
    monkeypatch.setattr("app.modules.system_check.check.get_system_check", no_refresh)
    monkeypatch.setattr(addons, "_state", {})

    before = addons.describe("transcription")
    assert before["download_mb"] == transcription.PACKAGE_MB + transcription.MODEL_MB["small"]
    assert before["state"] == "idle" and before["ready"] is False

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as client:
        # Another website cannot send the custom header, so it cannot start a download.
        assert (await client.post("/api/system/addons/transcription/install")).status_code == 422
        assert done == []
        assert (
            await client.post(
                "/api/system/addons/other/install", headers={"X-Solid-Confirm": "install"}
            )
        ).status_code == 404
        started = await client.post(
            "/api/system/addons/transcription/install", headers={"X-Solid-Confirm": "install"}
        )
        assert started.status_code == 202
        for task in list(addons._tasks):
            await task
        after = (await client.get("/api/system/addons/transcription")).json()

    assert done == [*transcription.PACKAGES, "small"]
    assert after["state"] == "done" and after["ready"] is True and after["download_mb"] == 0
