"""The check start after a move, and the person's answer to it."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_folder_move import FakeTools, make_clone
from test_move_api import App

from app import move_state, paths
from app.main import app as api
from app.services import folder_move
from app.services.folder_move import Move

HEADERS = {"X-Solid-Request": "1"}


@pytest.fixture(autouse=True)
def _fresh_tools() -> None:
    FakeTools.watched, FakeTools.rows, FakeTools.served_at = [], [], []
    FakeTools.backups = []
    FakeTools.cut_while_serving = None


@pytest.fixture
def moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Path, Path, TestClient]]:
    def make() -> tuple[Path, Path, TestClient]:
        clone, home = make_clone(tmp_path), tmp_path / "home"
        with Move(home, FakeTools) as move:
            assert move.begin(clone) == move_state.SWITCHED
            assert move.before_check_start()
        monkeypatch.setattr(paths, "DATA_HOME", home)
        monkeypatch.setattr(paths, "RESTART_FILE", home / ".solid_logs" / "restart.request")
        return clone, home, TestClient(api, base_url="http://localhost")

    return make


def test_a_copy_that_never_moved_says_so_and_takes_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    monkeypatch.setattr(paths, "RESTART_FILE", tmp_path / "restart.request")
    client = TestClient(api, base_url="http://localhost")
    assert client.get("/api/move/check").json()["state"] is None
    for answer in ("accept", "cancel", "dismiss"):
        assert client.post(f"/api/move/{answer}", headers=HEADERS).status_code == 409
    assert not (tmp_path / "restart.request").exists()


def test_accept_ends_the_move_and_asks_for_a_new_start(moved) -> None:
    clone, home, client = moved()
    said = client.get("/api/move/check").json()
    assert said["state"] == "check" and said["can_cancel"] and said["old_folder"] == str(clone)
    assert client.post("/api/move/accept", headers=HEADERS).status_code == 202
    assert paths.RESTART_FILE.is_file()
    assert move_state.clone_refusal(clone) is not None
    assert move_state.unfinished_move(home) is None

    assert client.get("/api/move/check").json()["state"] == "done"
    assert client.post("/api/move/dismiss", headers=HEADERS).status_code == 204
    assert client.get("/api/move/check").json()["state"] is None


def test_cancel_frees_the_old_copy_and_asks_for_a_new_start(moved) -> None:
    clone, home, client = moved()
    assert client.post("/api/move/cancel", headers=HEADERS).status_code == 202
    assert paths.RESTART_FILE.is_file()
    assert move_state.clone_refusal(clone) is None
    with Move(home, FakeTools) as move:
        assert move.at_start() == folder_move.OFFER


def test_a_move_cancelled_in_the_old_copy_is_not_accepted(moved) -> None:
    clone, _, client = moved()
    move_state.remove_marker(clone)
    assert client.post("/api/move/accept", headers=HEADERS).status_code == 409
    assert paths.RESTART_FILE.is_file()  # what runs no longer fits: start again
    assert client.get("/api/move/check").json()["state"] is None


def test_one_database_for_both_is_asked_before_cancelling_ends(tmp_path: Path) -> None:
    app = App(tmp_path)
    own = tmp_path / "own-database"
    clone = make_clone(tmp_path, f"DATA_DIR={own}\n")
    shutil.move(clone / ".solid_runtime" / "pgdata", own / "pgdata")
    assert app.post("begin", folder=str(clone)) == 202
    said = app.status()
    assert said["question"] == "leave" and said["can_cancel"]
    assert not app.done.exists()
    assert app.mover.move.at_start() == folder_move.LEAVE

    assert app.post("leave") == 202
    assert app.done.is_file()
    app.mover.move.close()  # the move part is ended before the app is started
    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.CHECK


@pytest.mark.parametrize("cancelled", [False, True])
def test_the_start_takes_the_check_only_for_a_move_still_marked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cancelled: bool,
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import local_services

    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        move.begin(clone)
    if cancelled:
        move_state.remove_marker(clone)  # as cancel-move in the old copy does
    monkeypatch.setattr(paths, "DATA_HOME", home)
    assert local_services.move_at_start() == 0
    question = "offer" if cancelled else "check"
    assert f'SOLID_PLAN {{"move": "{question}"}}' in capsys.readouterr().out


def switched(tmp_path: Path, env: str = "") -> tuple[Path, App]:
    """A finished copy in the move part, as after a restart (the lock given up)."""
    clone, app = make_clone(tmp_path, env), App(tmp_path)
    with Move(app.home, FakeTools) as move:
        assert move.begin(clone) == move_state.SWITCHED
    return clone, app


def test_the_drive_comes_back_and_try_again_goes_on(tmp_path: Path) -> None:
    clone, app = switched(tmp_path)
    away = clone.rename(tmp_path / "away")
    said = app.status()
    assert said["old_folder_gone"] and said["can_keep"] and said["question"] == "resume"

    away.rename(clone)
    assert not app.status()["old_folder_gone"] and not app.done.exists()
    assert app.post("resume") == 202
    assert app.status()["problem"] is None
    assert app.done.is_file()


def test_a_deleted_old_folder_and_the_copy_is_kept(tmp_path: Path) -> None:
    clone, app = switched(tmp_path)
    shutil.rmtree(clone)  # the test's own
    assert app.post("keep", confirmed=False) == 422
    assert app.post("keep", confirmed=True) == 202
    assert app.done.is_file()
    app.mover.move.close()
    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.NORMAL
    assert move_state.unfinished_move(app.home) is None


def test_a_kept_copy_marks_the_old_one_when_it_comes_back(tmp_path: Path) -> None:
    clone, app = switched(tmp_path)
    away = clone.rename(tmp_path / "away")
    assert app.post("keep", confirmed=True) == 202
    away.rename(clone)
    app.mover.move.close()
    with Move(app.home, FakeTools) as move:
        assert move.at_start() == folder_move.NORMAL
    marker = move_state.read_marker(clone)
    assert marker is not None and marker.state == move_state.MOVED


def test_a_half_copy_is_never_kept(tmp_path: Path) -> None:
    clone, app = make_clone(tmp_path), App(tmp_path)

    class Broken(FakeTools):
        def dump(self, port: int, into: Path) -> Path:
            raise OSError("no room")

    app = App(tmp_path, Broken)
    app.post("begin", folder=str(clone))
    app.mover.move.close()
    shutil.rmtree(clone)  # the test's own
    said = app.status()
    assert said["old_folder_gone"] and not said["can_keep"]
    assert app.post("keep", confirmed=True) == 202
    assert app.status()["problem"] and not app.done.exists()


def test_a_shared_database_with_the_folder_away_is_not_asked_to_go_on(tmp_path: Path) -> None:
    own = tmp_path / "own-database"
    clone = make_clone(tmp_path, f"DATA_DIR={own}\n")
    shutil.move(clone / ".solid_runtime" / "pgdata", own / "pgdata")
    app = App(tmp_path)
    assert app.post("begin", folder=str(clone)) == 202
    assert app.status()["question"] == "leave"
    app.mover.move.close()
    away = clone.rename(tmp_path / "away")
    said = app.status()
    assert said["question"] == "resume" and said["can_keep"] and not said["can_cancel"]

    away.rename(clone)
    assert app.post("resume") == 202
    assert app.status()["question"] == "leave" and not app.done.exists()
