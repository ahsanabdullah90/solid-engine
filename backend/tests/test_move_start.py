"""The installed app's start while moving an old copy's data is open: only the move part runs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app import paths
from app.services.folder_move import _not_ours
from app.supervisor import core, ending, run

BACKEND = Path(__file__).resolve().parents[1]


class Say(list):
    def __call__(self, text: str, *, stamp: bool = True) -> None:
        self.append(text)


def _ask(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *answers: str) -> tuple[list, object]:
    """Run what comes before the app, with the answers the move service would give."""
    supervised: list[list[str]] = []
    left = list(answers)

    class Stands:
        def __init__(self, wanted: list, **_: object) -> None:
            supervised.append([part.name for part in wanted])

        def run(self) -> int:
            return 0

    monkeypatch.setattr(run, "MOVE_DONE_FILE", tmp_path / "done")
    monkeypatch.setattr(run, "PORTS_FILE", tmp_path / "ports.json")
    monkeypatch.setattr(run, "step", lambda *_: json.dumps({"move": left.pop(0)}))
    monkeypatch.setattr(core, "Supervisor", Stands)
    result = run._move_first(Say(), lambda _: None, lambda: False, ending.Ending(), window=False)
    return supervised, result


def test_nothing_to_ask_starts_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert _ask(monkeypatch, tmp_path, "normal") == ([], False)


@pytest.mark.parametrize("question", ["offer", "confirm", "resume", "leave"])
def test_an_open_question_runs_the_move_part_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, question: str
) -> None:
    assert _ask(monkeypatch, tmp_path, question, "check") == ([["move"]], True)
    assert not (tmp_path / "ports.json").exists()


@pytest.mark.parametrize("question", ["offer", "confirm", "resume", "leave", "check"])
def test_an_update_is_refused_until_the_question_is_settled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    question: str,
) -> None:
    monkeypatch.setattr(run, "installed", lambda: True)
    monkeypatch.setattr(run, "step", lambda *_: json.dumps({"move": question}))
    monkeypatch.setattr(run.update_run, "begin", lambda *_: pytest.fail("the update began"))
    assert run.update(tmp_path / "x.nupkg", "0" * 64) == 1
    assert "Nothing was updated" in capsys.readouterr().out


def test_an_update_of_a_settled_app_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[Path] = []

    def begin(package: Path, sha256: str) -> None:
        asked.append(package)
        raise run.update_run.Refused("no such package")

    monkeypatch.setattr(run, "installed", lambda: True)
    monkeypatch.setattr(run, "step", lambda *_: json.dumps({"move": "normal"}))
    monkeypatch.setattr(run.update_run, "begin", begin)
    assert run.update(tmp_path / "x.nupkg", "0" * 64) == 1
    assert asked == [tmp_path / "x.nupkg"]


def test_a_real_start_of_an_installed_app_on_an_empty_folder(tmp_path: Path) -> None:
    program = tmp_path / "program"
    for folder in ("app", "scripts", "alembic"):
        shutil.copytree(
            BACKEND / folder,
            program / "backend" / folder,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    (program / paths.INSTALL_NOTE).write_text('{"installed": true, "version": "2.0.0+x"}')
    home = tmp_path / "local" / paths.DATA_FOLDER
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "REDIS_URL", "API_PORT", "DATA_DIR", "PYTHONPATH")
    }
    env.update(LOCALAPPDATA=str(tmp_path / "local"), SOLID_NO_POPUP="1")
    command = [sys.executable, str(program / "backend" / "scripts" / "run_app.py")]
    log = tmp_path / "start.log"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with log.open("wb") as out:
        app = subprocess.Popen(
            [*command, "start", "--no-window"], env=env, stdout=out, stderr=subprocess.STDOUT
        )
    try:
        end = time.monotonic() + 120
        while True:
            try:
                ports = json.loads((home / ".solid_logs" / "ports.json").read_text("utf-8"))
                url = f"http://127.0.0.1:{ports['api_port']}/api/move"
                with opener.open(url, timeout=5) as reply:
                    said = json.load(reply)
                break
            except (OSError, ValueError, KeyError):
                assert app.poll() is None, log.read_text(errors="replace")
                assert time.monotonic() < end, log.read_text(errors="replace")
                time.sleep(0.5)
        assert said["question"] == "offer"
        # What the supervisor and the move part put there does not stand in the move's way.
        assert _not_ours(home) == []
    finally:
        subprocess.run([*command, "stop"], env=env, check=False, timeout=180)
        try:
            app.wait(60)
        finally:
            app.kill()
    assert app.returncode == 0, log.read_text(errors="replace")
