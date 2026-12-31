"""Requests from another site, the development port and uploads that are too large."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI, File, UploadFile
from httpx import ASGITransport, AsyncClient

from app import config, main
from app.api.request_guard import TOO_LARGE, UploadLimit
from app.services.ingestion import DropError, sanitize_drop_filename

OWN = f"http://localhost:{config.settings.api_port}"


def _client(app: object = main.app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "cross-site", "Origin": OWN},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:3000"},
    ],
)
async def test_a_request_from_another_site_is_refused_a_read_too(headers: dict[str, str]) -> None:
    async with _client() as client:
        for path in ("/api/activity/export", "/api/drives", "/api/health"):
            assert (await client.get(path, headers=headers)).status_code == 403, path


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Site": "same-site", "Origin": OWN},
    ],
)
async def test_the_screen_and_a_script_are_still_answered(headers: dict[str, str]) -> None:
    async with _client() as client:
        answer = await client.get("/api/not-a-route", headers=headers)
    assert answer.status_code == 404


def test_the_development_port_is_trusted_only_by_an_api_started_by_hand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config.settings, "ui_port", 5173)
    monkeypatch.delenv(config.SERVES_SCREEN, raising=False)
    assert "http://localhost:5173" in config.control_center_origins()
    monkeypatch.setenv(config.SERVES_SCREEN, "1")
    assert config.control_center_origins() == {
        f"http://{host}:{config.settings.api_port}" for host in ("localhost", "127.0.0.1")
    }


def _upload_app(seen: list[int]) -> FastAPI:
    app = FastAPI()
    app.add_middleware(UploadLimit, limit_for=lambda path: 1000 if path == "/up" else None)

    @app.post("/up")
    async def up(file: UploadFile = File(...)) -> dict:
        seen.append(len(await file.read()))
        return {}

    return app


async def test_an_upload_within_the_limit_arrives() -> None:
    seen: list[int] = []
    async with _client(_upload_app(seen)) as client:
        answer = await client.post("/up", files={"file": ("a.txt", b"x" * 100)})
    assert answer.status_code == 200 and seen == [100]


async def test_an_upload_stated_too_large_is_refused_unread() -> None:
    seen: list[int] = []
    async with _client(_upload_app(seen)) as client:
        answer = await client.post("/up", files={"file": ("a.txt", b"x" * 5000)})
    assert answer.status_code == 413 and answer.json()["detail"] == TOO_LARGE and not seen


async def test_an_upload_without_a_length_is_counted_while_it_arrives() -> None:
    seen: list[int] = []
    taken: list[int] = []

    async def body() -> AsyncIterator[bytes]:
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
        for number in range(100):
            taken.append(number)
            yield b"x" * 100
        yield b"\r\n--x--\r\n"

    async with _client(_upload_app(seen)) as client:
        answer = await client.post(
            "/up", content=body(), headers={"Content-Type": "multipart/form-data; boundary=x"}
        )
    assert answer.status_code == 413 and not seen
    assert len(taken) < 20  # stopped soon after the limit, not after the whole body


def test_every_route_that_takes_a_file_has_a_limit() -> None:
    takes_a_file = {
        path
        for path, ways in main.app.openapi()["paths"].items()
        for way in ways.values()
        if "multipart/form-data" in way.get("requestBody", {}).get("content", {})
    }
    assert len(takes_a_file) == 2, takes_a_file
    assert all(main.upload_limit(path.replace("{root_id}", "1")) for path in takes_a_file)
    assert main.upload_limit("/api/roots") is None


@pytest.mark.parametrize("raw", ["?.?", ".?.", "* . *", "<>|", ". .", "a/..", " .: "])
def test_a_dropped_name_of_dots_and_removed_characters_is_refused(raw: str) -> None:
    with pytest.raises(DropError):
        sanitize_drop_filename(raw)


@pytest.mark.parametrize(
    ("raw", "name"), [("?.a.txt", "a.txt"), ("report?.pdf", "report.pdf"), ("x.? ", "x")]
)
def test_what_is_left_of_a_name_is_kept(raw: str, name: str) -> None:
    assert sanitize_drop_filename(raw) == name
