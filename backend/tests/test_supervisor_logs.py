from __future__ import annotations

import os
import time
from pathlib import Path

from app.supervisor import logs

DAY = 86400


def _written(path: Path, text: str, *, days_ago: float) -> None:
    path.write_text(text, encoding="utf-8")
    when = time.time() - days_ago * DAY
    os.utime(path, (when, when))


def test_a_log_is_added_to_on_the_same_day(tmp_path: Path) -> None:
    path = tmp_path / "part.log"
    path.write_text("before the start\n", encoding="utf-8")

    logs.Log(path).write(b"after\n")

    assert path.read_text(encoding="utf-8") == "before the start\nafter\n"
    assert list(tmp_path.iterdir()) == [path]


def test_a_new_day_starts_a_new_file(tmp_path: Path) -> None:
    path = tmp_path / "part.log"
    _written(path, "yesterday", days_ago=1.5)

    logs.Log(path).write(b"today")

    assert path.read_text(encoding="utf-8") == "today"
    assert (tmp_path / "part.log.1").read_text(encoding="utf-8") == "yesterday"


def test_an_old_file_is_kept_two_weeks(tmp_path: Path) -> None:
    path = tmp_path / "part.log"
    _written(path, "yesterday", days_ago=1.5)
    _written(tmp_path / "part.log.1", "last week", days_ago=7)
    _written(tmp_path / "part.log.2", "long ago", days_ago=15)

    logs.Log(path).write(b"today")

    kept = {p.name: p.read_text(encoding="utf-8") for p in tmp_path.iterdir()}
    assert kept == {"part.log": "today", "part.log.1": "yesterday", "part.log.2": "last week"}
