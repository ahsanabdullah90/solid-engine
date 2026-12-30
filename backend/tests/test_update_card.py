"""The update card's part of the backend: the request it leaves, and what it shows afterwards."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import paths, update_run, updater
from app.api import routes_update
from app.services import folder_picker


@pytest.fixture(autouse=True)
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    return tmp_path


def journal(state: str) -> None:
    update_run.journal_file().parent.mkdir(parents=True, exist_ok=True)
    update_run.journal_file().write_text(
        json.dumps({"old": "2.0.0", "new": "2.1.0", "state": state, "settled": True}),
        encoding="utf-8",
    )


def test_a_request_is_taken_once() -> None:
    update_run.ask(Path("D:/SolidEngine.nupkg"), "a" * 64)

    assert update_run.take_request() == (Path("D:/SolidEngine.nupkg"), "a" * 64)
    assert update_run.take_request() is None


def test_the_screen_is_told_what_became_of_the_update() -> None:
    assert update_run.last_result() is None

    journal(updater.ACCEPTED)
    assert update_run.last_result() == (True, "Updated from version 2.0.0 to 2.1.0.")

    journal(updater.GONE_BACK)
    worked, text = update_run.last_result() or (True, "")
    assert not worked and "did not work" in text

    update_run.note_refusal("There is not enough room.")  # later than the journal
    assert update_run.last_result() == (False, "There is not enough room.")


def request() -> routes_update.UpdateRequest:
    return routes_update.UpdateRequest(sha256="A" * 64)


def looked_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "new.nupkg"
    package.write_bytes(b"x")
    monkeypatch.setattr(routes_update, "_available", lambda: True)
    monkeypatch.setattr(routes_update, "_chosen", [Path("D:/SolidEngine.nupkg")])
    monkeypatch.setattr(update_run, "ready", lambda *_: ("2.0.0", "2.1.0", package))
    release = SimpleNamespace(version="2.1.0", date="2027-01-02", lines=("Faster.",))
    monkeypatch.setattr(
        routes_update,
        "about_package",
        lambda *_: SimpleNamespace(releases=[release], database_changes=True),
    )
    monkeypatch.setattr(Path, "stat", lambda self: SimpleNamespace(st_size=5 * 1024**2))


async def test_the_start_leaves_a_request_and_stops_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_at(tmp_path, monkeypatch)
    stopped: list[bool] = []
    asked: list[tuple[Path, str]] = []

    async def free(_: object) -> None:
        return None

    monkeypatch.setattr(routes_update, "_busy", free)
    monkeypatch.setattr(routes_update, "request_app_stop", lambda: stopped.append(True) or True)
    monkeypatch.setattr(update_run, "ask", lambda *what: asked.append(what))

    await routes_update.start_update(request(), "update", db=None)  # type: ignore[arg-type]

    assert asked == [(Path("D:/SolidEngine.nupkg"), "a" * 64)]
    assert stopped == [True]


async def test_nothing_is_stopped_while_something_is_under_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_at(tmp_path, monkeypatch)

    async def backing_up() -> bool:
        return True

    monkeypatch.setattr(routes_update, "backup_running", backing_up)
    monkeypatch.setattr(routes_update, "request_app_stop", lambda: pytest.fail("stopped"))

    with pytest.raises(HTTPException, match="backup is running"):
        await routes_update.start_update(request(), "update", db=None)  # type: ignore[arg-type]

    assert update_run.take_request() is None


async def test_a_refusal_is_given_in_its_own_words(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise update_run.Refused("The file does not have the fingerprint you gave.")

    monkeypatch.setattr(routes_update, "_available", lambda: True)
    monkeypatch.setattr(routes_update, "_chosen", [Path("D:/SolidEngine.nupkg")])
    monkeypatch.setattr(update_run, "ready", refuse)

    with pytest.raises(HTTPException, match="fingerprint you gave") as raised:
        await routes_update.check_update(request())

    assert raised.value.status_code == 409


def test_the_file_window_asks_for_a_package() -> None:
    assert "askopenfilename" in folder_picker._TKINTER_PACKAGE
    assert "askdirectory" not in folder_picker._TKINTER_PACKAGE
    assert "askdirectory" in folder_picker._TKINTER


async def test_nothing_is_started_without_a_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes_update, "_available", lambda: True)
    monkeypatch.setattr(routes_update, "_chosen", [])
    monkeypatch.setattr(routes_update, "request_app_stop", lambda: pytest.fail("stopped"))

    with pytest.raises(HTTPException, match="Choose the update file"):
        await routes_update.start_update(request(), "update", db=None)  # type: ignore[arg-type]

    assert update_run.take_request() is None
    with pytest.raises(ValueError, match="path"):  # a request may not name a file
        routes_update.UpdateRequest(sha256="a" * 64, path="//server/share/x.nupkg")  # type: ignore[call-arg]


async def test_the_file_window_sets_the_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes_update, "_chosen", [])
    monkeypatch.setattr(folder_picker, "pick_package", lambda: "D:/SolidEngine.nupkg")
    await routes_update.pick_update_file()
    monkeypatch.setattr(folder_picker, "pick_package", lambda: None)
    await routes_update.pick_update_file()

    assert routes_update._package() == Path("D:/SolidEngine.nupkg")
