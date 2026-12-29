"""The Browse button's folder window, and the path typed or picked."""

from __future__ import annotations

import subprocess

import pytest
from pydantic import ValidationError

from app.api.schemas import WatchedRootCreate
from app.services import folder_picker


def _answers(monkeypatch: pytest.MonkeyPatch, *results: tuple[int, str]) -> list[list[str]]:
    commands: list[list[str]] = []
    queue = list(results)

    def fake(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        code, out = queue.pop(0)
        return subprocess.CompletedProcess(command, code, out.encode("utf-8"), b"")

    monkeypatch.setattr(folder_picker, "_run", fake)
    return commands


def test_the_chosen_folder_comes_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folder_picker.sys, "platform", "win32")
    commands = _answers(monkeypatch, (0, "D:/Mes fichiers/اردو"))

    assert folder_picker.pick_folder() == "D:\\Mes fichiers\\اردو"
    assert len(commands) == 1


def test_a_closed_window_chooses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, (0, ""))

    assert folder_picker.pick_folder() is None


def test_without_tkinter_windows_uses_its_own_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folder_picker.sys, "platform", "win32")
    commands = _answers(monkeypatch, (3, ""), (0, "E:\\Photos"))

    assert folder_picker.pick_folder() == "E:\\Photos"
    assert commands[1][0] == "powershell"


def test_no_window_to_show_says_to_type_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folder_picker.sys, "platform", "linux")
    _answers(monkeypatch, (3, ""))

    with pytest.raises(folder_picker.PickerUnavailable, match="Type the path"):
        folder_picker.pick_folder()


def test_a_window_left_open_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    def late(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(command, folder_picker.TIMEOUT_SECONDS)

    monkeypatch.setattr(folder_picker, "_run", late)

    assert folder_picker.pick_folder() is None


@pytest.mark.parametrize("typed", ['"D:\\Work"', "  D:\\Work  ", ' "D:\\Work" '])
def test_quotation_marks_and_spaces_around_a_path_are_removed(typed: str) -> None:
    assert WatchedRootCreate(name="Work", root_path=typed).root_path == "D:\\Work"


def test_a_path_of_only_quotation_marks_is_refused() -> None:
    with pytest.raises(ValidationError):
        WatchedRootCreate(name="Work", root_path='""')


async def test_counts_leave_out_files_that_are_gone() -> None:
    from types import SimpleNamespace

    from app.api.routes import root_file_counts
    from app.db.models import AssetStatus

    rows = [
        ("r1", AssetStatus.NEW, 7),
        ("r1", AssetStatus.INDEXED, 4),
        ("r1", AssetStatus.LINKED, 1),
        ("r1", AssetStatus.ERROR, 2),
        ("r1", AssetStatus.MISSING, 9),
        ("r2", AssetStatus.QUARANTINED, 3),
    ]

    class Db:
        async def execute(self, _query: object) -> SimpleNamespace:
            return SimpleNamespace(all=lambda: rows)

    counts = await root_file_counts(Db())  # type: ignore[arg-type]

    assert {k: v.model_dump() for k, v in counts.items()} == {
        "r1": {"found": 14, "read": 5, "waiting": 7}
    }
