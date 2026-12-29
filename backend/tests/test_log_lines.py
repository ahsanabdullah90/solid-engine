from __future__ import annotations

import io
import logging
import subprocess
import sys
import threading
import uuid
import warnings
from pathlib import Path

import pytest
from sqlalchemy.exc import DBAPIError

from app import log_lines
from app.db.session import engine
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
    hooks = sys.excepthook, threading.excepthook, warnings.showwarning
    stream = io.StringIO()
    log_lines.set_up("api", stream)
    token = request_number.set(NUMBER)
    yield stream.getvalue
    request_number.reset(token)
    logging.captureWarnings(False)
    sys.excepthook, threading.excepthook, warnings.showwarning = hooks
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


def test_an_error_put_into_the_words_loses_its_statement_and_values(written) -> None:
    value = "-".join(("planted", "value"))
    error = DBAPIError(
        f"INSERT INTO assets VALUES ('{value}')",
        (value,),
        Exception(f"duplicate key\nDETAIL:  Key (filename)=({value}) exists."),
    )
    assert value in str(error)

    logging.getLogger("solid_engine.test").warning("Failed marking as ERROR: %s", error)

    assert value not in written() and "duplicate key [values left out]" in written()


def test_the_database_keeps_values_out_of_its_own_errors() -> None:
    assert engine.sync_engine.hide_parameters


ENDS_ON_AN_ERROR = """
import sys, threading, warnings
from app import log_lines

log_lines.set_up("watcher")
folder = "/".join(("", "home", "z" + "ed", "Sec" + "ret Folder"))
warnings.warn("cannot read " + folder + "/a.pdf")

def fail():
    raise OSError("in a thread: " + folder)

thread = threading.Thread(target=fail)
thread.start()
thread.join()
raise OSError("the end: " + folder + "/Sal" + "ary.pdf")
"""


def test_an_error_nothing_caught_and_a_warning_go_through_the_format() -> None:
    done = subprocess.run(
        [sys.executable, "-c", ENDS_ON_AN_ERROR],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert done.returncode == 1
    for planted in ("zed", "Secret", "Salary"):
        assert planted not in done.stderr
    assert done.stderr.count("CRITICAL watcher [-] solid_engine.crash") == 2
    assert "WARNING watcher [-] py.warnings" in done.stderr
