from __future__ import annotations

import io
import logging
import uuid

import pytest

from app import log_lines
from app.services.activity import request_number

NUMBER = uuid.uuid4().hex


@pytest.fixture
def written():
    """What a part's log holds, with every logger put back afterwards."""
    loggers = [
        logging.getLogger(),
        *(logging.getLogger(n) for n in logging.root.manager.loggerDict),
    ]
    kept = [(one, one.level, one.handlers[:], one.propagate) for one in loggers]
    stream = io.StringIO()
    log_lines.set_up("api", stream)
    token = request_number.set(NUMBER)
    yield stream.getvalue
    request_number.reset(token)
    for one, level, handlers, propagate in kept:
        one.setLevel(level)
        one.handlers[:], one.propagate = handlers, propagate


def test_one_line_carries_the_part_and_the_request_number(written) -> None:
    logging.getLogger("solid_engine.test").info("Moved %s files", 3)

    assert f"INFO api [{NUMBER}] solid_engine.test: Moved 3 files\n" in written()


def test_other_libraries_say_only_warnings(written) -> None:
    logging.getLogger("httpx").info("GET http://somewhere/a-search")
    logging.getLogger("httpx").warning("slow")

    assert "a-search" not in written() and "slow" in written()


def test_no_folder_name_or_private_number_is_written(written) -> None:
    log = logging.getLogger("solid_engine.test")
    log.info("Could not open %s", r"C:\Users\zed\Secret Folder\Salary of Zed.pdf")
    log.info("Number 35202-1234567-1")
    try:
        raise OSError("denied: '/home/zed/Medical Report.pdf'")
    except OSError:
        log.exception("Failed")

    said = written()
    for planted in ("zed", "Zed", "Secret", "Salary", "Medical", "35202-1234567-1"):
        assert planted not in said
    assert "OSError" in said and "[path].pdf" in said


def test_a_database_errors_values_are_left_out(written) -> None:
    value = "-".join(("planted", "value"))  # not a word of this file's own lines
    try:
        try:
            raise ValueError(f"duplicate key\nDETAIL:  Key (filename)=({value}) exists.")
        except ValueError as first:
            raise RuntimeError(f"failed [SQL: INSERT] [parameters: ('{value}',)]") from first
    except RuntimeError:
        logging.getLogger("solid_engine.test").exception("Could not save")

    said = written()
    assert "planted-value" not in said
    assert "ValueError: duplicate key [values left out]" in said
    assert "RuntimeError: failed [values left out]" in said


def test_a_requests_line_has_no_query(written) -> None:
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/api/search?q=planted", "1.1", 200
    )

    assert '"GET /api/search HTTP/1.1" 200' in written() and "planted" not in written()


def test_a_jobs_line_has_neither_what_it_was_given_nor_what_it_returned(written) -> None:
    worker = logging.getLogger("arq.worker")
    worker.info("%6.2fs → %s(%s)%s", 0.1, "id:ingest_file_job", "'planted-a'", "")
    worker.info("%6.2fs ← %s ● %s", 0.2, "id:ingest_file_job", "'planted-b'")

    assert "planted" not in written() and written().count("id:ingest_file_job") == 2
