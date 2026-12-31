"""How fast the app answers with a large made-up library. Run by the full checks (daily).

`RUN_BUDGETS=1` with a database whose name contains `test`; `BUDGET_FILES` sets the size. Each
limit is about three times what was measured with 30,000 files on a 4-core Linux machine (never
under half a second), since shared build machines differ: what this catches is a request that
has become several times slower.
"""

from __future__ import annotations

import asyncio
import os
import random
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest
from made_up_library import MODEL, fill
from sqlalchemy.engine import make_url

from app import main
from app.config import settings
from app.db.models import Base
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services.passage_search import find_passages

pytestmark = pytest.mark.skipif(
    not (
        os.environ.get("RUN_BUDGETS") and "test" in (make_url(settings.database_url).database or "")
    ),
    reason="set RUN_BUDGETS=1 and a test database",
)

FILES = int(os.environ.get("BUDGET_FILES", "30000"))  # 100,000 takes over ten minutes to fill
# The first requests of a page, with the seconds each may take.
PAGES = {
    "/api/dashboard/summary": 1.5,
    "/api/assets": 0.5,
    "/api/assets?status=INBOX": 0.5,
    "/api/proposals": 0.5,
    "/api/duplicates": 0.5,
    "/api/projects": 0.5,
    "/api/health/projects": 0.5,
    "/api/activity": 0.5,
    "/api/audit": 0.5,
    "/api/roots": 0.5,
    "/api/roots/file-counts": 0.5,
    "/api/analytics/storage": 0.5,
    "/api/digest/weekly": 0.5,
    "/api/backup/status": 0.5,
    "/api/backup/health": 0.5,
    "/api/backup/folders": 0.8,
    "/api/backup/snapshots": 0.5,
    "/api/activity/export": 6.0,  # a download of every line
}
SEARCH_SECONDS = 5.0
START_SECONDS = 12.0
MEMORY_MB = 700  # the app without AI models


async def _pages(slow: list[str]) -> None:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        for path, limit in PAGES.items():
            started = time.perf_counter()
            answer = await client.get(path)
            took = time.perf_counter() - started
            assert answer.status_code == 200, (path, answer.text[:200])
            print(f"{took:6.2f} s {path}")
            if took > limit:
                slow.append(f"{path}: {took:.1f} s (limit {limit} s)")


async def _searches(slow: list[str]) -> None:
    vector = [random.random() - 0.5 for _ in range(1024)]
    for question, count in (("kabar lodem", 6), ("miraf suten vego", 400)):
        async with AsyncSessionLocal() as db:
            started = time.perf_counter()
            found = await find_passages(db, question, vector=vector, model=MODEL, limit=count)
            took = time.perf_counter() - started
        print(f"{took:6.2f} s {count} passages for {question!r}: {len(found)} found")
        assert found
        if took > SEARCH_SECONDS:
            slow.append(f"search for {count} passages: {took:.1f} s")


def _start(slow: list[str]) -> None:
    """The app as a process of its own: how long until it answers, and what it holds at rest."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)]
    started = time.perf_counter()
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        while True:
            try:
                httpx.get(f"http://127.0.0.1:{port}/api/health", trust_env=False).raise_for_status()
                break
            except httpx.HTTPError:
                assert process.poll() is None and time.perf_counter() - started < 120
                time.sleep(0.2)
        took = time.perf_counter() - started
        held = psutil.Process(process.pid).memory_info().rss / 1024**2
    finally:
        process.terminate()
        process.wait(30)
    print(f"{took:6.2f} s until the app answers, {held:.0f} MB held")
    if took > START_SECONDS:
        slow.append(f"start: {took:.1f} s")
    if held > MEMORY_MB:
        slow.append(f"memory at rest: {held:.0f} MB")


async def test_pages_and_search_answer_in_time(tmp_path: Path) -> None:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    try:
        async with engine.begin() as conn:
            await fill(conn, FILES, str(tmp_path))
        slow: list[str] = []
        await _pages(slow)
        await _searches(slow)
        await asyncio.to_thread(_start, slow)
        assert not slow, f"Too slow with {FILES} files: {slow}"
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
