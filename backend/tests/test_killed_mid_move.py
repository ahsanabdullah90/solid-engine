"""A file move cut off by the end of its process: the original is never lost."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_supervisor_processes import BACKEND, until

CONTENT = b"the only copy of something" * 100_000

# Moves a file as to another drive (copy, check, remove), and stops for good where it is told to.
MOVER = """
import os, shutil, sys, time
from pathlib import Path
from app.services import executor

source, target, where = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
real_replace, real_copy = os.replace, shutil.copy2

def replace(a, b):
    if Path(str(a)).name == source.name:
        raise OSError("another drive")  # so it copies instead of renaming
    real_replace(a, b)
    if where == "before removing the original":
        wait()

def copy(a, b):
    if where == "while copying":
        Path(b).write_bytes(Path(a).read_bytes()[:1000])
        wait()
    return real_copy(a, b)

def wait():
    print("here", flush=True)
    time.sleep(600)

executor.os.replace, executor.shutil.copy2 = replace, copy
executor._verified_move(source, target)
"""


@pytest.mark.parametrize("where", ["while copying", "before removing the original"])
def test_the_original_is_whole_after_the_move_is_killed(tmp_path: Path, where: str) -> None:
    source, target = tmp_path / "here" / "report.pdf", tmp_path / "there" / "report.pdf"
    source.parent.mkdir()
    source.write_bytes(CONTENT)
    mover = subprocess.Popen(
        [sys.executable, "-c", MOVER, str(source), str(target), where],
        cwd=BACKEND,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert mover.stdout and mover.stdout.readline().strip() == "here"
    finally:
        mover.kill()
        mover.wait(30)
    assert until(lambda: mover.poll() is not None)

    assert source.read_bytes() == CONTENT
    if where == "while copying":
        assert not target.exists()  # only a part, under a name the app never reads
        assert [p.name.endswith(".solid_tmp") for p in target.parent.iterdir()] == [True]
    else:
        assert target.read_bytes() == CONTENT  # two good copies, neither lost
