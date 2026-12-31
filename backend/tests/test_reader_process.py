"""The reader's child process: reused, replaced when a file hangs or kills it."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.services.readers import process as process_module
from app.services.readers.items import Limits, Reason
from app.services.readers.process import ReaderProcess, read_whole
from app.services.readers.result import ReadResult


def _job(path: Path, limits: Limits) -> ReadResult:
    """Stands in for a reader: the file's name says how it misbehaves."""
    if path.name == "hangs":
        time.sleep(60)
    if path.name == "kills":
        os._exit(1)
    if path.name == "raises":
        raise MemoryError
    return ReadResult(str(os.getpid()), False, (), True, True)


@pytest.fixture
def reader() -> Iterator[ReaderProcess]:
    process = ReaderProcess(_job, seconds=20, files_per_child=3)
    yield process
    process.close()


def test_one_child_is_reused_and_then_replaced(reader: ReaderProcess) -> None:
    children = [reader.read("a.txt").text for _ in range(4)]
    assert children[0] == children[1] == children[2] != children[3]
    assert str(os.getpid()) not in children


@pytest.mark.parametrize("name", ["kills", "raises"])  # killed, and out of memory
def test_a_file_that_breaks_the_reader_is_tried_three_times(
    reader: ReaderProcess, name: str
) -> None:
    assert reader.read(name) is None and reader.read(name) is None  # to be read another time
    result = reader.read(name)
    assert not result.complete and not result.text_complete
    why = Reason.DAMAGED if name == "kills" else Reason.NO_MEMORY
    assert [skip.reason for skip in result.skipped] == [why]
    assert reader.read("a.txt").complete  # the next file is read


def test_a_file_that_hangs_is_given_up() -> None:
    process = ReaderProcess(_job, seconds=3)
    try:
        process.read("a.txt")  # the child is running, so only the hang is timed
        result = process.read("hangs")
        assert not result.complete
        assert [skip.reason for skip in result.skipped] == [Reason.TIMEOUT]
        assert process.read("a.txt").complete
    finally:
        process.close()


def test_the_real_reader_finds_a_number_far_past_what_is_stored(tmp_path: Path) -> None:
    long_file = tmp_path / "notes.txt"
    long_file.write_text("timber and nails\n" * 30_000 + "identity card 35201-1234567-1\n")
    process = ReaderProcess(read_whole)
    try:
        result = process.read(long_file)
    finally:
        process.close()
    assert result.private_found and result.complete
    assert "35201" not in result.text


def test_the_result_carries_the_fingerprint_of_what_was_read(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    result = read_whole(file, Limits())
    assert result is not None and result.sha256 == hashlib.sha256(b"words").hexdigest()


def test_a_file_that_changes_while_read_gives_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.txt"
    file.write_text("words")
    real = process_module.collect

    def changing(*args, **kwargs) -> ReadResult:
        result = real(*args, **kwargs)
        file.write_text("other words")
        return result

    monkeypatch.setattr(process_module, "collect", changing)
    assert read_whole(file, Limits()) is None


def test_a_file_with_no_reader_is_not_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "film.mp4"
    file.write_bytes(b"x")
    monkeypatch.setattr(process_module, "_fingerprint", lambda path: pytest.fail("hashed"))
    result = read_whole(file, Limits())
    assert result is not None and result.sha256 is None and not result.complete
    assert [s.reason for s in result.skipped] == [Reason.NO_READER]


def test_close_ends_a_slow_reading_and_keeps_nothing() -> None:
    process = ReaderProcess(_job, seconds=50)
    assert process.read("a.txt") is not None  # the child is running
    results: list = []
    slow = threading.Thread(target=lambda: results.append(process.read("hangs")))
    slow.start()
    time.sleep(1)
    started = time.monotonic()
    process.close()
    slow.join(10)
    assert time.monotonic() - started < 10 and not slow.is_alive()
    assert results == [None]
    assert process.read("a.txt") is None and process._process is None
