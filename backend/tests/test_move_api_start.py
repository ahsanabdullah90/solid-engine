"""The API while the app's data is being moved to a folder of its own."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main, move_state, paths

# Every step of the start that writes to the database or to a folder.
WRITES = (
    "create_tables_dev",
    "seed_default_categories",
    "seed_default_schedules",
    "disable_broad_learned_rules",
    "pause_unsafe_roots",
    "settle_pending_moves",
    "close_cut_sets",
    "tidy_sealed_earlier",
    "clear_open_check_leftovers",
    "clear_left_over_copies",
    "prepare_workflow_tables",
    "record_incident",
    "report_synced_data_folder",
)


def start_and_stop() -> None:
    async def run() -> None:
        async with main.lifespan(main.app):
            await asyncio.sleep(0)

    asyncio.run(run())


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every step of the start replaced by a note that it ran."""
    ran: list[str] = []

    def noted(name: str) -> Any:
        async def step(*_: Any, **__: Any) -> None:
            ran.append(name)

        return step

    @contextlib.asynccontextmanager
    async def session() -> Any:
        ran.append("session")
        yield None

    for name in (*WRITES, "apply_overrides_to_process", "get_system_check"):
        monkeypatch.setattr(main, name, noted(name))
    monkeypatch.setattr(main, "AsyncSessionLocal", session)
    monkeypatch.setattr(main, "loop_supports_psycopg", lambda: False)
    monkeypatch.setattr(main.settings, "auto_create_tables_dev", True)
    return ran


@pytest.mark.parametrize("state", [move_state.MOVING, move_state.MOVED])
def test_a_marked_copy_opens_no_database_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, done: list[str], state: str
) -> None:
    monkeypatch.setattr(paths, "PROGRAM_DIR", tmp_path)
    move_state.write_marker(tmp_path, move_state.Marker(state, str(tmp_path / "new")))

    with pytest.raises(RuntimeError, match="Solid Engine"):
        start_and_stop()
    assert done == []


@pytest.mark.parametrize("state", [None, move_state.SWITCHED, move_state.DONE])
def test_the_start_writes_only_when_no_move_waits_to_be_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, done: list[str], state: str | None
) -> None:
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    if state:
        move_state.write_journal(tmp_path, move_state.Journal(state, str(tmp_path / "clone")))

    start_and_stop()

    wrote = set(done) & set(WRITES)
    assert wrote == (set() if state == move_state.SWITCHED else set(WRITES))
    assert "apply_overrides_to_process" in done  # it only reads


@pytest.mark.parametrize(
    "path", ["/api/proposals/1/decide", "/api/audit/1/rollback", "/api/roots", "/api/nothing"]
)
def test_no_change_is_taken_until_the_move_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    move_state.write_journal(
        tmp_path, move_state.Journal(move_state.SWITCHED, str(tmp_path / "clone"))
    )
    client = TestClient(main.app, base_url="http://localhost", headers={"X-Solid-Request": "1"})

    for send in (client.post, client.put, client.patch, client.delete):
        answer = send(path)
        assert answer.status_code == 409 and "not finished" in answer.json()["detail"]
    # The move's own answers get through, to say what is in their way: here, no old folder.
    for answer_path in main.MOVE_ANSWERS:
        answer = client.post(answer_path)
        assert answer.status_code == 409 and "old folder" in answer.json()["detail"]
    # Without the header nothing is said about a move at all.
    bare = TestClient(main.app, base_url="http://localhost")
    assert bare.post(path).status_code == 403


def test_after_accepting_a_change_waits_for_a_new_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, done: list[str]
) -> None:
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    monkeypatch.setattr(main.app.state, "restart_needed", False, raising=False)
    clone = str(tmp_path / "clone")
    move_state.write_journal(tmp_path, move_state.Journal(move_state.SWITCHED, clone))
    client = TestClient(main.app, base_url="http://localhost", headers={"X-Solid-Request": "1"})

    start_and_stop()
    move_state.write_journal(tmp_path, move_state.Journal(move_state.DONE, clone))

    answer = client.post("/api/nothing")
    assert answer.status_code == 409 and "Restart Solid Engine" in answer.json()["detail"]
    done.clear()
    start_and_stop()
    assert client.post("/api/nothing").status_code == 404  # through to the routes
    assert set(done) >= set(WRITES)
