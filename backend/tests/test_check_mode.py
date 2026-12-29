"""Check mode: the API alone, as it is started after an update, changes nothing."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app import main, run_part
from app.config import settings
from app.db.models import AuditLog, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine

BACKEND = Path(__file__).resolve().parents[1]
_DB_NAME = make_url(settings.database_url).database or ""


async def test_the_start_does_nothing_in_a_check(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("the start of a check ran something")

    for name in (
        "AsyncSessionLocal",
        "create_tables_dev",
        "prepare_workflow_tables",
        "record_incident",
        "get_system_check",
        "report_synced_data_folder",
        "check_again_after_update",
    ):
        monkeypatch.setattr(main, name, never)
    monkeypatch.setattr(main.activity, "record", never)
    monkeypatch.setattr(main.app.state, "checking", True, raising=False)

    async with main.lifespan(main.app):
        pass


@pytest.mark.parametrize(
    ("method", "path", "reaches_the_app"),
    [
        ("GET", "/api/health", True),
        ("GET", "/", True),
        ("HEAD", "/assets/index.js", True),
        ("POST", "/api/health", False),
        ("GET", "/api/proposals", False),
        ("POST", "/api/proposals/1/decide", False),
        ("PUT", "/", False),
    ],
)
async def test_only_health_and_the_screen_are_answered(
    method: str, path: str, reaches_the_app: bool
) -> None:
    async def inner(scope: dict, receive: object, send: object) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    transport = ASGITransport(app=run_part.OnlyLooks(inner))
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        reply = await client.request(method, path)
    assert reply.status_code == (200 if reaches_the_app else 503)


async def test_a_socket_is_closed() -> None:
    async def inner(*_: object) -> None:
        raise AssertionError("reached the app")

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    await run_part.OnlyLooks(inner)({"type": "websocket", "path": "/ws"}, None, send)
    assert sent == [{"type": "websocket.close", "code": 1013}]


@pytest.mark.parametrize(("checking", "code"), [(True, 503), (False, 200)])
async def test_a_check_is_not_passed_without_redis(
    monkeypatch: pytest.MonkeyPatch, checking: bool, code: int
) -> None:
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(main.app.state, "checking", checking, raising=False)
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        reply = await client.get("/api/health")
    assert reply.status_code == code
    assert reply.json()["status"] == "degraded"


def test_only_the_api_can_be_checked() -> None:
    with pytest.raises(SystemExit):
        run_part.main(["worker", "--check"])


async def _as_it_is() -> dict[str, tuple[int, str]]:
    """Every table: how many rows, and the last transaction that wrote one of them."""
    async with engine.connect() as conn:
        names = await conn.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        return {
            name: tuple(
                (
                    await conn.execute(
                        text(f"SELECT count(*), coalesce(max(xmin::text), '') FROM \"{name}\"")
                    )
                ).one()
            )
            for name in sorted(names)
        }


def _get(url: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as reply:
        return json.load(reply)


@pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)
async def test_a_checked_api_changes_nothing_in_the_database(tmp_path: Path) -> None:
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    try:
        # What an ordinary start would act on: a folder it would pause, a move it would settle.
        async with AsyncSessionLocal() as db:
            db.add(WatchedRoot(name="the app", root_path=str(BACKEND)))
            db.add(AuditLog(action_type="move", source_path="a", dest_path="b"))
            await db.commit()
        before = await _as_it_is()

        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        log = tmp_path / "api.log"
        with log.open("wb") as out:
            api = subprocess.Popen(
                [sys.executable, "-m", "app.run_part", "api", "--port", str(port), "--check"],
                cwd=BACKEND,
                env={**os.environ, "PYTHONPATH": str(BACKEND)},
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        try:
            end = time.monotonic() + 90
            while True:
                try:
                    said = _get(f"http://127.0.0.1:{port}/api/health")
                    break
                except (OSError, urllib.error.URLError):
                    assert api.poll() is None, log.read_text(errors="replace")
                    assert time.monotonic() < end, log.read_text(errors="replace")
                    time.sleep(0.5)
            assert said["status"] == "ok"
        finally:
            api.stdin.close()  # how the supervisor asks a part to stop
            assert api.wait(30) == 0, log.read_text(errors="replace")

        assert await _as_it_is() == before
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
