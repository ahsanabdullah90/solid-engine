"""A backup tool that runs for hours: ended when the app closes or it stops moving."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.modules.backups import runner as backup_runner
from app.services import long_run


@pytest.fixture(autouse=True)
def not_closing() -> Iterator[None]:
    long_run._closing.clear()
    yield
    long_run._closing.clear()


def _python(code: str) -> list[str]:
    return [sys.executable, "-u", "-c", code]


def test_a_run_gives_its_output_and_keeps_no_progress_lines() -> None:
    proc = long_run.run(
        _python("print('at 1'); print('done')"),
        on_line=lambda line: line if line.startswith("at ") else None,
    )

    assert (proc.returncode, proc.stdout) == (0, "done\n")


def test_a_run_with_no_new_progress_is_ended() -> None:
    same = "import time\nwhile True:\n    print('at 1'); time.sleep(0.05)"

    with pytest.raises(long_run.Ended, match="no progress"):
        long_run.run(_python(same), on_line=lambda line: line, stall=0.5, poll=0.05)


def test_the_limit_ends_a_run_that_keeps_moving() -> None:
    with pytest.raises(long_run.Ended, match="longer than"):
        long_run.run(_python("import time; time.sleep(60)"), limit=0.3, poll=0.05)


def test_closing_the_app_ends_the_run_at_once_and_starts_no_other() -> None:
    threading.Timer(0.3, long_run.stop_all).start()
    started = time.monotonic()

    with pytest.raises(long_run.Ended, match="closing"):
        long_run.run(_python("import time; time.sleep(60)"), poll=0.05)
    with pytest.raises(long_run.Ended):
        long_run.run(_python("print(1)"))

    assert time.monotonic() - started < 15


def test_an_ended_copy_leaves_no_half_file_under_its_name(tmp_path: Path) -> None:
    source, dest = tmp_path / "source", tmp_path / "dest"
    source.mkdir()
    dest.mkdir()
    for name in ("done.bin", "half.bin", "older.bin"):
        (source / name).write_bytes(b"x" * 100)
    started = time.time()
    shutil.copy2(source / "done.bin", dest / "done.bin")
    (dest / "half.bin").write_bytes(b"x" * 100)  # full size at once, as robocopy makes it
    os.utime(source / "half.bin", (started - 500, started - 500))
    (dest / "older.bin").write_bytes(b"x")  # an earlier run's, not written by this one
    os.utime(dest / "older.bin", (started - 900, started - 900))

    renamed = backup_runner.set_aside_half_copies(source, dest, started)

    assert [p.name for p in renamed] == ["half.bin.unfinished"]
    assert sorted(p.name for p in dest.iterdir()) == [
        "done.bin",
        "half.bin.unfinished",
        "older.bin",
    ]


def test_restics_names_keep_their_urdu_letters() -> None:
    name = "\u062d\u0633\u0627\u0628 \u06a9\u062a\u0627\u0628.txt"
    wrote = f"import sys; sys.stdout.buffer.write({name!r}.encode('utf-8'))"

    assert long_run.run(_python(wrote), encoding="utf-8").stdout == name


@pytest.mark.skipif(sys.platform != "win32", reason="robocopy is a Windows program")
def test_robocopy_gives_signs_of_life_while_one_file_is_copied(tmp_path: Path) -> None:
    """The plain copy is ended after 30 quiet minutes, so its lines must arrive as it goes."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "big.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    seen: list[float] = []

    def line(_text: str) -> int:
        seen.append(time.monotonic())
        return len(seen)

    command = ["robocopy", str(source), str(tmp_path / "dest"), "/E", "/IPG:100"]
    proc = long_run.run(command, on_line=line, poll=0.05)
    ended = time.monotonic()

    assert proc.returncode < 8
    assert len([at for at in seen if at < ended - 1]) > 5


@pytest.mark.skipif(shutil.which("restic") is None, reason="restic is not installed")
def test_after_a_stopped_backup_the_next_one_runs_and_leaves_no_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESTIC_PASSWORD", "made-up")
    monkeypatch.setattr(backup_runner, "build_restic_env", lambda _file=None: dict(os.environ))
    monkeypatch.setattr(backup_runner, "backup_excluded_dirs", list)
    folder, repo = tmp_path / "files", str(tmp_path / "repo")
    folder.mkdir()
    for i in range(4):
        (folder / f"{i}.bin").write_bytes(os.urandom(8 * 1024 * 1024))
    subprocess.run(["restic", "-r", repo, "init"], check=True, capture_output=True)
    real = long_run.run

    def slowed(command: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        return real([*command, "--limit-upload", "8000"], **kw)  # about 4 s for it all

    monkeypatch.setattr(long_run, "run", slowed)
    stop = threading.Timer(2, long_run.stop_all)
    stop.start()
    with pytest.raises(long_run.Ended):
        backup_runner.run_restic_backup([folder], repository=repo)
    long_run._closing.clear()
    monkeypatch.setattr(long_run, "run", real)
    again = backup_runner.run_restic_backup([folder], repository=repo)

    assert again["status"] == "ok" and again["summary"]["snapshot_id"]
    # What the stopped run had stored is used again only from restic's last saved index, which
    # it writes about every 10 minutes: too long for a test.
    locks = list(Path(repo, "locks").iterdir())
    assert locks == []
