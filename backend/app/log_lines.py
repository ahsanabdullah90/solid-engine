"""The one format of the app's log lines, for the API, the worker and the watcher.

Each part writes to its standard error; the supervisor keeps that in the part's log file. A log
is made to be shown when something is wrong, so it holds no folders, file names from paths,
private numbers, search words, job arguments or database values.
"""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from types import TracebackType

from app.services.activity import request_number
from app.services.incidents import redact_for_sharing

FORMAT = "%(asctime)s %(levelname)s {part} [%(ref)s] %(name)s: %(message)s"
# The app's own loggers and those of what runs it. Other libraries say warnings and errors only:
# their ordinary lines can name addresses and what was asked for.
TALKS = ("app", "solid_engine", "arq", "uvicorn")
# Where a database error starts to quote the statement and its values.
QUOTED_FROM = ("[SQL:", "\nDETAIL:", "[parameters:")


def _without_values(text: str) -> str:
    cuts = [at for at in (text.find(mark) for mark in QUOTED_FROM) if at >= 0]
    return f"{text[: min(cuts)].rstrip()} [values left out]" if cuts else text


class Lines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        """Only what was said is cleaned: the time, the logger and the number stay as they are."""
        said = logging.makeLogRecord(record.__dict__)
        said.msg = redact_for_sharing(_without_values(record.getMessage()))  # an error in the words
        said.args = None
        said.ref = request_number.get() or "-"
        said.exc_text = None
        return super().format(said)

    def formatException(self, ei: tuple) -> str:
        """Each error of the chain: where it was, its kind and its words without values."""
        chain: list[BaseException] = []
        error = ei[1]
        while error is not None and error not in chain:
            chain.append(error)
            error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        said = []
        for one in reversed(chain):
            frames = "".join(traceback.format_tb(one.__traceback__))
            said.append(f"{frames}{type(one).__name__}: {_without_values(str(one))}")
        return redact_for_sharing("\n".join(said))


def no_query(record: logging.LogRecord) -> bool:
    """A request's line without what follows the ``?``: search words are there."""
    if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
        client, method, path, version, status = record.args
        record.args = (client, method, str(path).split("?")[0], version, status)
    return True


def no_job_values(record: logging.LogRecord) -> bool:
    """The worker's job lines without what the job was given and what it returned."""
    text, args = str(record.msg), record.args
    if record.name == "arq.worker" and isinstance(args, tuple):
        if "→ %s(%s)" in text and len(args) == 4:
            record.args = (args[0], args[1], "", args[3])
        elif "← %s ●" in text and len(args) == 3:
            record.args = (args[0], args[1], "")
    return True


def _crashed(kind: type[BaseException], error: BaseException, trace: TracebackType | None) -> None:
    """An error nothing caught, which Python would print itself, past the format."""
    if issubclass(kind, KeyboardInterrupt):
        sys.__excepthook__(kind, error, trace)
        return
    logging.getLogger("solid_engine.crash").critical(
        "The part ended on an error", exc_info=(kind, error, trace)
    )


def _thread_crashed(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is not None and args.exc_type is not SystemExit:
        _crashed(args.exc_type, args.exc_value, args.exc_traceback)


def set_up(part: str, stream: object = None) -> None:
    """Send every logger of this process through the one format."""
    handler = logging.StreamHandler(stream or sys.stderr)  # type: ignore[arg-type]
    handler.setFormatter(Lines(FORMAT.format(part=part)))
    handler.addFilter(no_query)
    handler.addFilter(no_job_values)
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
    sys.excepthook, threading.excepthook = _crashed, _thread_crashed
    logging.captureWarnings(True)
    for name in list(logging.root.manager.loggerDict):
        if name.split(".")[0] in TALKS:
            logger = logging.getLogger(name)
            logger.handlers.clear()
            logger.propagate = True
            logger.setLevel(logging.NOTSET)
    for name in TALKS:
        logging.getLogger(name).setLevel(logging.INFO)
