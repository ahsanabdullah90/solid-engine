"""The API does not start in a copy of the app that is marked as moving or moved."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app import main, move_state, paths


@pytest.mark.parametrize("state", [move_state.MOVING, move_state.MOVED])
def test_a_marked_copy_opens_no_database_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    monkeypatch.setattr(paths, "PROGRAM_DIR", tmp_path)
    move_state.write_marker(tmp_path, move_state.Marker(state, str(tmp_path / "new")))
    opened: list[str] = []
    monkeypatch.setattr(main, "AsyncSessionLocal", lambda: opened.append("session"))
    monkeypatch.setattr(main, "create_tables_dev", lambda: opened.append("tables"))

    async def start() -> None:
        async with main.lifespan(main.app):
            raise AssertionError("the API started")

    with pytest.raises(RuntimeError, match="Solid Engine"):
        asyncio.run(start())
    assert opened == []
