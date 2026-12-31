"""Read a whole file for private content in one child process, kept and reused.

A file that hangs or crashes its reader costs the child, not the app: the child is stopped, a
new one is started for the next file, and this file counts as not read.

The child fingerprints the file before and after it reads: a result belongs to exactly those
bytes, and a file that changed in between gives none.
"""

from __future__ import annotations

import hashlib
import multiprocessing
import threading
from collections.abc import Callable
from dataclasses import replace
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from app.services.privacy import detect_sensitivity
from app.services.readers import read_parts, supported
from app.services.readers.items import Limits, Part, Reason, Skipped
from app.services.readers.result import ReadResult, collect
from app.services.readers.scan import clear_pictures

READ_SECONDS = 60.0
# A child is replaced after this many files, so that nothing a library keeps grows without end.
FILES_PER_CHILD = 200
CHILD_TRIES = 3
_NO_MEMORY = "out of memory"  # what a child says before it ends for that

Job = Callable[[Path, Limits], ReadResult | None]


def _fingerprint(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        return None


def read_whole(path: Path, limits: Limits) -> ReadResult | None:
    """One file from start to end: what may be stored, and whether any of it looks private.

    None when the file changed while it was read, or could not be fingerprinted. A file with no
    reader is not opened at all: hashing a long video would take the child's whole time.
    """
    if not supported(path):
        return _not_read(Reason.NO_READER)
    before = _fingerprint(path)
    result = collect(
        read_parts(path, limits=limits), lambda text: detect_sensitivity("", "", text, False)
    )
    if before is None or before != _fingerprint(path):
        return None
    return replace(result, sha256=before)


def _not_read(reason: Reason) -> ReadResult:
    return ReadResult(
        text="",
        private_found=False,  # not known: `complete` says so, and nothing may be sent on it
        skipped=(Skipped(Part.BODY, reason),),
        complete=False,
        text_complete=False,
    )


def _serve(connection: Connection, job: Job) -> None:
    """The child: one file at a time until the parent goes away."""
    while True:
        try:
            path, limits = connection.recv()
        except (EOFError, OSError):
            return
        try:
            result = job(path, limits)
        except MemoryError:
            connection.send(_NO_MEMORY)
            return  # this child ends: what it holds goes with it
        except BaseException:  # the parent is told, never left waiting
            result = _not_read(Reason.DAMAGED)
        connection.send(result)


class ReaderProcess:
    def __init__(
        self,
        job: Job = read_whole,
        *,
        seconds: float = READ_SECONDS,
        files_per_child: int = FILES_PER_CHILD,
    ) -> None:
        self._job = job
        self._seconds = seconds
        self._files_per_child = files_per_child
        self._lock = threading.Lock()  # one file at a time
        self._process: multiprocessing.process.BaseProcess | None = None
        self._connection: Any = None  # a pipe end; its class differs by system
        self._files = 0
        self._closed = False
        self._deaths: dict[str, int] = {}  # files the child died on, since this process started

    def read(self, path: str | Path, *, limits: Limits | None = None) -> ReadResult | None:
        """Blocks until the file is read, at most `seconds` once the child is running.

        None also when the reader was closed, or the child was killed or ran out of memory on the
        file: it is to be read another time. A file that does this three times is damaged.
        """
        with self._lock:
            if self._closed:
                return None
            if self._process is not None and (
                not self._process.is_alive() or self._files >= self._files_per_child
            ):
                self._stop()
            connection = self._connection or self._start()
            self._files += 1
            if self._closed:  # closed while the child was starting
                self._stop()
                return None
            limits = limits or Limits()
            seconds = self._seconds
            if (
                Path(path).suffix.lower() == ".pdf" and limits.ocr_pages
            ):  # pages read from their picture take longer
                seconds += limits.ocr_seconds + limits.ocr_page_seconds
            try:
                connection.send((Path(path), limits))
                if not connection.poll(seconds):
                    self._stop()
                    return None if self._closed else _not_read(Reason.TIMEOUT)
                result: ReadResult | str | None = connection.recv()
            except (EOFError, OSError):  # the child died
                return self._died_on(path, Reason.DAMAGED)
            if isinstance(result, str):
                return self._died_on(path, Reason.NO_MEMORY)
            return result

    def _died_on(self, path: str | Path, why: Reason) -> ReadResult | None:
        """None to try again another time; after `CHILD_TRIES`, a result that says why not."""
        self._stop()
        if self._closed:
            return None
        deaths = self._deaths[str(path)] = self._deaths.get(str(path), 0) + 1
        return None if deaths < CHILD_TRIES else _not_read(why)

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Ends a running reading at once; no child is started again."""
        self._closed = True  # set before looking for the child: read() checks after starting one
        process = self._process
        if process is not None:
            process.kill()
        with self._lock:
            self._stop()

    def _start(self) -> Any:
        # "spawn" on every system, as on Windows: a forked child would carry the parent's
        # open connections and threads.
        context = multiprocessing.get_context("spawn")
        ours, theirs = context.Pipe()
        process = context.Process(target=_serve, args=(theirs, self._job), daemon=True)
        process.start()
        theirs.close()
        self._process, self._connection, self._files = process, ours, 0
        return ours

    def _stop(self) -> None:
        if self._connection is not None:
            self._connection.close()
        if self._process is not None:
            self._process.join(2)
            if self._process.is_alive():
                self._process.kill()
                self._process.join()
            clear_pictures(self._process.pid)  # a killed child could not tidy up
        self._process = self._connection = None
        self._files = 0
