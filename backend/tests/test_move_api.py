"""The move part: what the installed app answers before it has a database."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_folder_move import FakeTools, make_clone, put

from app import move_state
from app.move_api import Mover, create_app
from app.services import folder_move
from app.services.folder_move import Move

HEADERS = {"X-Solid-Request": "1"}


@pytest.fixture(autouse=True)
def _fresh_tools() -> None:
    FakeTools.watched, FakeTools.rows, FakeTools.served_at = [], [], []
    FakeTools.backups = []
    FakeTools.cut_while_serving = None


class App:
    def __init__(self, tmp_path: Path, tools: type = FakeTools) -> None:
        self.home = tmp_path / "home"
        self.done = self.home / ".solid_logs" / "move-done.request"
        self.mover = Mover(self.home, self.done, Move(self.home, tools))
        self.client = TestClient(create_app(self.mover), base_url="http://localhost")

    def post(self, path: str, **body: object) -> int:
        answer = self.client.post(f"/api/move/{path}", json=body or None, headers=HEADERS)
        if answer.status_code == 202 and self.mover.thread:
            self.mover.thread.join(30)
        return answer.status_code

    def status(self) -> dict:
        return self.client.get("/api/move").json()


def test_an_empty_folder_is_offered_the_move_and_reading_writes_nothing(tmp_path: Path) -> None:
    app = App(tmp_path)
    said = app.status()
    assert said["question"] == "offer" and said["step"] is None and not said["running"]
    assert not app.home.exists()


@pytest.mark.parametrize("path", ["begin", "resume", "cancel", "fresh", "pick"])
def test_a_change_needs_the_screens_header(tmp_path: Path, path: str) -> None:
    app = App(tmp_path)
    assert app.client.post(f"/api/move/{path}", json={}).status_code == 403


def test_another_host_name_is_refused(tmp_path: Path) -> None:
    app = App(tmp_path)
    assert app.client.get("/api/move", headers={"host": "evil.example"}).status_code == 400


def test_a_move_runs_to_the_check_and_tells_the_supervisor(tmp_path: Path) -> None:
    clone, app = make_clone(tmp_path), App(tmp_path)
    assert app.post("begin", folder=str(clone)) == 202
    assert app.status()["step"] == move_state.SWITCHED
    assert app.done.is_file()


@pytest.mark.parametrize("folder", ["", "clone", "/no/such/folder"])
def test_only_a_folder_that_is_there_can_be_begun_from(tmp_path: Path, folder: str) -> None:
    app = App(tmp_path)
    assert app.post("begin", folder=folder) == 422


def test_a_refusal_is_said_and_nothing_goes_on(tmp_path: Path) -> None:
    clone, app = make_clone(tmp_path), App(tmp_path)
    put(clone / "backend" / "alembic" / "versions" / "9999_from_the_future.py", "")
    assert app.post("begin", folder=str(clone)) == 202
    said = app.status()
    assert "newer than this app" in said["problem"] and said["question"] == "offer"
    assert not app.done.exists()
    assert move_state.clone_refusal(clone) is None  # nothing was marked


def test_an_unexpected_error_names_no_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken(FakeTools):
        def dump(self, port: int, into: Path) -> Path:
            raise KeyError(str(into))

    clone, app = make_clone(tmp_path), App(tmp_path, Broken)
    assert app.post("begin", folder=str(clone)) == 202
    said = app.status()
    assert said["question"] == "resume" and "KeyError" in said["problem"]
    assert str(tmp_path) not in caplog.text and str(tmp_path) not in said["problem"]


def test_cancel_in_the_middle_of_a_step_waits_for_it_to_end(tmp_path: Path) -> None:
    inside, go_on = threading.Event(), threading.Event()

    class Slow(FakeTools):
        def dump(self, port: int, into: Path) -> Path:
            inside.set()
            assert go_on.wait(30)
            return super().dump(port, into)

    clone, app = make_clone(tmp_path), App(tmp_path, Slow)
    started = app.client.post("/api/move/begin", json={"folder": str(clone)}, headers=HEADERS)
    assert started.status_code == 202 and inside.wait(30)

    assert app.client.post("/api/move/cancel", headers=HEADERS).status_code == 202
    said = app.status()
    assert said["cancelling"] and said["running"]
    # The old copy stays stopped while its database is still being read.
    assert move_state.clone_refusal(clone) is not None
    second = app.client.post("/api/move/resume", headers=HEADERS)
    assert second.status_code == 409

    go_on.set()
    app.mover.thread.join(30)
    said = app.status()
    assert said["step"] == move_state.CANCELLED and said["question"] == "offer"
    assert said["left_behind"] == str(app.home) and said["left_behind_bytes"] > 0
    assert move_state.clone_refusal(clone) is None
    assert not app.done.exists()


def test_after_a_cancel_starting_fresh_sets_the_half_copy_aside(tmp_path: Path) -> None:
    clone, app = make_clone(tmp_path), App(tmp_path)
    put(app.home / ".solid_runtime" / "supervisor.lock", "")
    with Move(app.home, FakeTools) as move:
        move.begin(clone)
        move.cancel()
    assert folder_move.has_database(app.home)
    # Started again: the half copy is never started on.
    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.OFFER

    assert app.post("fresh", confirmed=False) == 422
    assert app.post("fresh", confirmed=True) == 202

    assert app.status()["problem"] is None and app.done.is_file()
    assert not folder_move.has_database(app.home)
    assert (app.home / ".solid_runtime" / "supervisor.lock").is_file()  # the supervisor's own
    assert list(app.home.glob("earlier-*/.solid_runtime/pgdata/PG_VERSION"))  # kept, not deleted
    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.NORMAL


def test_a_move_under_way_cannot_be_thrown_away_by_starting_fresh(tmp_path: Path) -> None:
    class Broken(FakeTools):
        def dump(self, port: int, into: Path) -> Path:
            raise OSError("no")

    clone, app = make_clone(tmp_path), App(tmp_path, Broken)
    app.post("begin", folder=str(clone))
    assert app.post("fresh", confirmed=True) == 202
    assert "Cancel it first" in app.status()["problem"]
    assert not app.done.exists()


def test_an_app_that_has_a_database_is_asked_nothing(tmp_path: Path) -> None:
    put(tmp_path / "home" / ".env", "A=1\n")
    with Move(tmp_path / "home", FakeTools) as move:
        assert move.at_start() == folder_move.NORMAL


def test_a_cancelled_and_a_fresh_start_are_both_offered_and_never_normal(tmp_path: Path) -> None:
    """So an update, which asks the same question, is refused after a cancel too."""
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        assert move.at_start() == folder_move.OFFER
        move.begin(clone)
        move.cancel()
    with Move(home, FakeTools) as move:
        assert move.at_start() == folder_move.OFFER


class Failing(FakeTools):
    fail = True

    def dump(self, port: int, into: Path) -> Path:
        if Failing.fail:
            raise OSError("no")
        return super().dump(port, into)


def test_an_old_folder_that_is_gone_can_only_be_left_for_a_fresh_start(tmp_path: Path) -> None:
    Failing.fail = True
    clone, app = make_clone(tmp_path), App(tmp_path, Failing)
    app.post("begin", folder=str(clone))
    app.mover.move.close()
    away = tmp_path / "unplugged"
    clone.rename(away)

    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.RESUME  # the move part runs and says so
    said = app.status()
    assert said["old_folder_gone"] and not said["can_cancel"]
    assert str(clone) in said["problem"] and "cancel-move" in said["problem"]

    assert app.post("fresh", confirmed=True) == 202
    assert app.status()["problem"] is None and app.done.is_file()
    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.NORMAL
    # The old copy keeps its marker, and can free itself.
    assert move_state.clone_refusal(away) is not None
    move_state.cancel_from_clone(away)
    assert move_state.clone_refusal(away) is None


def test_a_cancel_of_an_earlier_step_does_not_cancel_the_next_try(tmp_path: Path) -> None:
    Failing.fail = True
    clone, app = make_clone(tmp_path), App(tmp_path, Failing)
    app.post("begin", folder=str(clone))
    app.mover.move.cancel_asked.set()  # asked as the step was failing
    Failing.fail = False

    assert app.post("resume") == 202

    assert app.status()["step"] == move_state.SWITCHED


def test_the_half_copy_is_measured_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clone, app = make_clone(tmp_path), App(tmp_path)
    with Move(app.home, FakeTools) as move:
        move.begin(clone)
        move.cancel()
    measured: list[int] = []
    monkeypatch.setattr(app.mover.move, "left_behind", lambda: measured.append(1) or (app.home, 7))
    assert [app.status()["left_behind_bytes"] for _ in range(3)] == [7, 7, 7]
    assert measured == [1]


def test_a_journal_that_cannot_be_read_is_said(tmp_path: Path) -> None:
    app = App(tmp_path)
    put(app.home / move_state.JOURNAL_NAME, "not json")
    said = app.status()
    assert "damaged" in said["problem"]
