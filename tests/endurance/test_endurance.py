"""How the endurance run judges what it measured. No app, no database, no Windows."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))  # the script uses its neighbour e2e.py
_spec = importlib.util.spec_from_file_location("endurance", SCRIPTS / "endurance.py")
assert _spec is not None and _spec.loader is not None
endurance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(endurance)


def _row(path: Path, digest: str, status: str = "INDEXED") -> dict:
    return {"full_path": str(path), "sha256": digest, "status": status}


def test_a_list_that_agrees_with_the_disk_passes(tmp_path: Path) -> None:
    want = {str(tmp_path / "a.txt"): "1"}
    listed = [
        _row(tmp_path / "a.txt", "1"),
        _row(tmp_path / "gone.txt", "2", "MISSING"),
        _row(tmp_path / endurance.LOAD_MARKER, "3"),
    ]
    assert endurance.differences(want, listed) == []


def test_every_kind_of_difference_is_named(tmp_path: Path) -> None:
    want = {str(tmp_path / n): "1" for n in ("lost.txt", "changed.txt", "unread.txt")}
    listed = [
        _row(tmp_path / "changed.txt", "2"),
        _row(tmp_path / "unread.txt", "1", "ERROR"),
        _row(tmp_path / "not-marked.txt", "1"),
    ]
    wrong = endurance.differences(want, listed)
    assert [text.split(":")[0] for text in wrong] == [
        "not in the app's list",
        "listed as present but not there",
        "the app knows other content",
        "could not be read",
    ]


def _rows(early: int, late: int) -> list[dict]:
    return [{"arq_mb": early if n < 12 else late, "database_mb": n * 100} for n in range(20)]


def test_steady_memory_passes_a_long_run() -> None:
    said, failed = endurance.growth(_rows(100, 140), 300)
    assert said == ["arq_mb: 100 early, 140 at the end"] and failed == []


def test_growing_memory_fails_a_long_run_only() -> None:
    assert endurance.growth(_rows(100, 200), 300)[1] == ["arq_mb grew from 100 to 200"]
    assert endurance.growth(_rows(100, 200), 30)[1] == []


def test_a_run_with_hardly_a_sample_fails() -> None:
    assert endurance.growth(_rows(1, 1)[:3], 30)[1] == ["only 3 samples were taken"]


def test_only_an_incident_the_script_did_not_cause_fails() -> None:
    expected = {"error_code": "WATCHER_COOLDOWN", "message": "busy"}
    other = {"error_code": "SCAN_FAILED", "message": "stopped"}
    assert endurance.unexpected([expected]) == []
    assert endurance.unexpected([expected, other]) == ["incident SCAN_FAILED: stopped"]
