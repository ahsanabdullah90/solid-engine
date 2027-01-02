from __future__ import annotations

import asyncio
import ctypes
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserver

from app import move_state
from app.db.models import WatchedRoot
from app.db.models_incidents import IncidentSeverity
from app.db.session import AsyncSessionLocal
from app.services import activity, job_queue
from app.services.hashing import should_ignore
from app.services.incidents import record_incident
from app.services.root_marker import folder_is_here
from app.services.workload import WorkLevel, folder_level, watches_live

logger = logging.getLogger("solid_engine.watcher")

DEBOUNCE_SECONDS = 4.0
ROOT_SYNC_INTERVAL_SECONDS = 30.0
MANDATORY_IGNORE_GLOBS = (
    ".solid_quarantine",
    ".solid_cache",
    ".solid_logs",
    ".solid_vault",
    "*.solid_tmp",
)


class FailureCooldownTracker:
    """Suppress repeated watchdog -> ARQ loops for paths that fail consecutively."""

    def __init__(self, max_failures: int = 3, cooldown_seconds: float = 300.0) -> None:
        self.max_failures = max_failures
        self.cooldown_seconds = cooldown_seconds
        self._failures: dict[str, int] = {}
        self._cooldown_until: dict[str, float] = {}

    def is_in_cooldown(self, path: str, *, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        until = self._cooldown_until.get(path)
        if until is None:
            return False
        if current >= until:
            self._cooldown_until.pop(path, None)
            self._failures.pop(path, None)
            return False
        return True

    def record_failure(self, path: str, *, now: float | None = None) -> bool:
        """Increment failure count; returns True when the path transitions into cooldown."""
        current = time.monotonic() if now is None else now
        if self.is_in_cooldown(path, now=current):
            return False
        count = self._failures.get(path, 0) + 1
        self._failures[path] = count
        if count >= self.max_failures:
            self._cooldown_until[path] = current + self.cooldown_seconds
            return True
        return False

    def record_success(self, path: str) -> None:
        self._failures.pop(path, None)
        self._cooldown_until.pop(path, None)


class DebouncedRootHandler(FileSystemEventHandler):
    """Captures OS file events, filters ignores, and debounces rapid saves before enqueuing ARQ jobs."""

    def __init__(
        self,
        root_id: str,
        root_path: Path,
        ignore_globs: list[str],
        loop: asyncio.AbstractEventLoop,
        pending_events: dict[tuple[str, str], tuple[str, float]],
        cooldowns: FailureCooldownTracker | None = None,
        processing_level: str | None = None,
        folder_levels: dict[str, str] | None = None,
    ) -> None:
        self.root_id = root_id
        self.root_path = root_path
        self.processing_level = processing_level
        self.folder_levels = dict(folder_levels or {})
        self.ignore_globs = list(dict.fromkeys([*(ignore_globs or []), *MANDATORY_IGNORE_GLOBS]))
        self.loop = loop
        self.pending_events = pending_events
        self.cooldowns = cooldowns or FailureCooldownTracker()
        self.given_up = False  # its watch is dropped: a late event from it counts for nothing

    def _record(self, path_str: str, event_type: str) -> None:
        if self.given_up:
            return
        path = Path(path_str)
        if should_ignore(path, self.root_path, self.ignore_globs):
            return
        level = folder_level(
            str(self.root_path), self.processing_level, self.folder_levels, path.parent
        )
        if level in (WorkLevel.SKIP, WorkLevel.LIST):
            return  # listed folders are refreshed by the nightly scan, not watched live
        resolved = str(path.resolve())
        if self.cooldowns.is_in_cooldown(resolved):
            return
        key = (self.root_id, resolved)
        self.loop.call_soon_threadsafe(
            self.pending_events.__setitem__, key, (event_type, time.monotonic())
        )

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "upsert")

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "upsert")

    def on_deleted(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "delete")

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "delete")
            self._record(event.dest_path, "upsert")


STOP_SECONDS = 5.0
RETRY_SECONDS = 30.0  # then doubling, for a watch that never worked
RETRY_AT_MOST_SECONDS = 3600.0


def _open_probe(folder: Path) -> int | None:
    """Windows: a handle of our own on a watched folder, which stops answering once its drive is
    pulled out. Nothing is read through it: asking the handle a watch is waiting on would itself
    wait until that folder changes."""
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateFileW.restype = ctypes.c_void_p
    # Read attributes; share everything, so it is in nobody's way; FILE_FLAG_BACKUP_SEMANTICS
    # is what opens a folder.
    handle = kernel32.CreateFileW(str(folder), 0x80, 0x7, None, 3, 0x02000000, None)
    return None if handle in (None, ctypes.c_void_p(-1).value) else handle


def _probe_answers(handle: int) -> bool:
    info = ctypes.create_string_buffer(64)  # BY_HANDLE_FILE_INFORMATION is 52 bytes
    return bool(ctypes.WinDLL("kernel32").GetFileInformationByHandle(ctypes.c_void_p(handle), info))


def _close_probe(entry: _ActiveWatchEntry) -> None:
    if entry.probe is not None:
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(entry.probe))
        entry.probe = None


def _still_watching(entry: _ActiveWatchEntry) -> bool:
    """False once the watch has lost its drive, also when the drive is back already."""
    for emitter in getattr(entry.observer, "emitters", ()):
        if not emitter.is_alive():
            return False
        reader = getattr(emitter, "_reader", None)
        if reader is not None and getattr(reader, "_handle", "") is None:
            return False  # Windows: its reading thread ended on an error
    if entry.probe is None:
        return True
    answers = _probe_answers(entry.probe)
    if answers:
        entry.answered = True
    # A handle counts as lost only once it has answered: where it never does (some network
    # folders may not), that would set the watch and scan the folder again for ever.
    return answers or not entry.answered


def _stopper(observer: Any) -> threading.Thread:
    """Stop a watch beside the caller. On a drive that was pulled out this can wait for good,
    so nothing waits for it without a limit."""

    def stop() -> None:
        try:
            observer.stop()
            observer.join()
        except Exception as exc:
            logger.warning("A folder watch did not stop cleanly: %s", exc)

    thread = threading.Thread(target=stop, daemon=True)
    thread.start()
    return thread


@dataclass
class _ActiveWatchEntry:
    signature: tuple
    use_polling: bool
    observer: Any
    watch: Any
    handler: DebouncedRootHandler
    probe: int | None = None  # Windows, native watches: see _open_probe
    answered: bool = False  # the probe has said yes at least once
    proven: bool = False  # still working at a look after the one that set it


class RootWatchManager:
    """Hot-reloadable manager supporting native OS observers and per-root USB/NAS PollingObservers."""

    def __init__(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        pending_events: dict[tuple[str, str], tuple[str, float]],
        cooldowns: FailureCooldownTracker | None = None,
        native_observer_factory: Callable[[], Any] | None = None,
        polling_observer_factory: Callable[[int], Any] | None = None,
    ) -> None:
        self.loop = loop
        self.pending_events = pending_events
        self.cooldowns = cooldowns or FailureCooldownTracker()
        self.native_observer_factory = native_observer_factory or Observer
        self.polling_observer_factory = polling_observer_factory or (
            lambda timeout: PollingObserver(timeout=timeout)
        )
        self._active: dict[str, _ActiveWatchEntry] = {}
        self._away: set[str] = set()  # wanted, but the folder was not at its path
        self._back: set[str] = set()  # returned since, and not yet scanned
        self._failing: dict[str, tuple[int, float]] = {}  # watches that never worked: tries, next
        self._unwatchable: set[str] = set()  # setting their watch raised; said once

    @staticmethod
    def _root_signature(root: Any) -> tuple:
        return (
            str(Path(root.root_path)),
            tuple(root.ignore_globs or ()),
            bool(getattr(root, "use_polling", False)),
            max(1, int(getattr(root, "poll_interval_seconds", 10))),
            getattr(root, "processing_level", None) or "full",
            tuple(sorted((getattr(root, "folder_levels", None) or {}).items())),
        )

    def _unschedule(self, root_id: str, *, wait: float = STOP_SECONDS) -> None:
        entry = self._active.pop(root_id, None)
        if entry is None:
            return
        entry.handler.given_up = True
        _close_probe(entry)
        _stopper(entry.observer).join(timeout=wait)

    @staticmethod
    def _is_here(root: Any) -> bool:
        return folder_is_here(
            Path(root.root_path),
            str(root.id),
            scanned_before=getattr(root, "last_reconciled_at", None) is not None,
        )

    def take_returned(self) -> list[str]:
        """The folders that came back since this was last asked: each needs one scan."""
        back, self._back = sorted(self._back), set()
        return back

    def _schedule_root(self, root: Any, sig: tuple) -> bool:
        root_path = Path(root.root_path)
        rid = str(root.id)
        if not self._is_here(root):
            if rid not in self._away:
                logger.warning("Folder is not there, so it is not watched yet: %s", root_path)
                self._away.add(rid)
            return False
        use_polling = sig[2]
        poll_interval = sig[3]
        handler = DebouncedRootHandler(
            root_id=rid,
            root_path=root_path,
            ignore_globs=list(root.ignore_globs or []),
            loop=self.loop,
            pending_events=self.pending_events,
            cooldowns=self.cooldowns,
            processing_level=getattr(root, "processing_level", None),
            folder_levels=getattr(root, "folder_levels", None),
        )

        # Each folder has an observer of its own, so a watch that is stuck holds up no other.
        observer = (
            self.polling_observer_factory(poll_interval)
            if use_polling
            else self.native_observer_factory()
        )
        try:
            watch = observer.schedule(handler, str(root_path), recursive=True)
            observer.start()
        except Exception as exc:  # one folder's trouble must not leave the others unwatched
            _stopper(observer)
            if rid not in self._unwatchable:
                logger.warning("Folder cannot be watched live: %s: %s", root_path, exc)
                self._unwatchable.add(rid)
            return False
        self._unwatchable.discard(rid)
        entry = _ActiveWatchEntry(sig, use_polling, observer, watch, handler)
        if not use_polling:
            entry.probe = _open_probe(root_path)
        self._active[rid] = entry
        _still_watching(entry)  # a first answer, before anything can happen
        kind = "Polling" if use_polling else "Native"
        logger.info("%s watch of folder %s -> %s", kind, root.id, root_path)
        if rid in self._away:  # what changed while it was away is not in any event
            self._away.discard(rid)
            self._back.add(rid)
        return True

    def put_back(self, root_ids: list[str]) -> None:
        """A scan that could not be asked for yet: these come again at the next look."""
        self._back.update(root_ids)

    def sync_roots(self, roots: list[Any]) -> dict[str, int]:
        """Reconcile active watches with enabled WatchedRoot records."""
        desired: dict[str, tuple[Any, tuple]] = {}
        for root in roots:
            # A folder that is only listed is refreshed nightly instead of watched live.
            if getattr(root, "enabled", True) and watches_live(root):
                desired[str(root.id)] = (root, self._root_signature(root))

        added = 0
        removed = 0
        updated = 0

        for rid in list(self._active.keys()):
            if rid not in desired:
                self._unschedule(rid)
                self._failing.pop(rid, None)
                removed += 1

        for rid, (root, sig) in desired.items():
            existing = self._active.get(rid)
            broken = False
            if existing is not None:
                here = self._is_here(root)
                broken = not (here and _still_watching(existing))
                if not broken:
                    existing.proven = True
                    self._failing.pop(rid, None)
                elif here and not existing.proven:
                    # It never worked, as on a share that sends no changes: tried again ever
                    # more rarely, and no scan is asked for.
                    tries, due = self._failing.get(rid, (0, 0.0))
                    if time.monotonic() < due:
                        continue
                    if not tries:
                        logger.warning("Live watching does not work for %s", root.root_path)
                    wait = min(RETRY_SECONDS * 2**tries, RETRY_AT_MOST_SECONDS)
                    self._failing[rid] = (tries + 1, time.monotonic() + wait)
                else:
                    self._away.add(rid)  # it worked before: one scan once it is set again
            if existing is not None and broken:
                self._unschedule(rid, wait=0)  # dropped without waiting: it may be stuck
                if self._schedule_root(root, sig):
                    updated += 1
                else:
                    removed += 1
            elif existing is not None:
                if existing.signature == sig:
                    continue
                self._unschedule(rid)
                if self._schedule_root(root, sig):
                    updated += 1
                else:
                    removed += 1
            elif self._schedule_root(root, sig):
                added += 1

        return {"added": added, "removed": removed, "updated": updated, "active": len(self._active)}

    def stop_all(self) -> None:
        stopping = []
        for entry in self._active.values():
            entry.handler.given_up = True
            _close_probe(entry)
            stopping.append(_stopper(entry.observer))
        self._active.clear()
        until = time.monotonic() + STOP_SECONDS
        for thread in stopping:
            thread.join(timeout=max(0.0, until - time.monotonic()))


async def _queue_ready(
    pool: Any,
    pending: dict[tuple[str, str], tuple[str, float]],
    cooldowns: FailureCooldownTracker,
    now: float,
) -> None:
    """Queue the changes that have settled. One that cannot be queued stays on the list."""
    ready = [
        (key, ev_type)
        for key, (ev_type, ts) in list(pending.items())
        if now - ts >= DEBOUNCE_SECONDS
    ]
    for (root_id, file_path), ev_type in ready:
        if cooldowns.is_in_cooldown(file_path):
            continue  # kept: tried again when the pause is over
        pending.pop((root_id, file_path), None)
        try:
            job = "ingest_file_job" if ev_type == "upsert" else "handle_deleted_path_job"
            await pool.enqueue_job(job, root_id, file_path)
            cooldowns.record_success(file_path)
            logger.info("Enqueued %s for %s", ev_type, file_path)
        except Exception as exc:
            # A later event for the same file, seen meanwhile, is the one that counts.
            pending.setdefault((root_id, file_path), (ev_type, now))
            entered = cooldowns.record_failure(file_path)
            logger.warning("Watcher enqueue failed for %s: %s", file_path, exc)
            if entered:
                await record_incident(
                    service="watcher",
                    severity=IncidentSeverity.WARNING,
                    error_code="WATCHER_COOLDOWN",
                    message=f"Paused watcher events for {Path(file_path).name} after repeated enqueue failures: {exc}",
                    exc=exc,
                    context={"root_id": root_id, "path": file_path},
                )


async def run_watcher_daemon(stop_event: asyncio.Event | None = None) -> None:
    """Watch all enabled WatchedRoots (hot-reloading every 30s) and flush debounced jobs into ARQ."""
    if reason := move_state.clone_refusal() or move_state.unfinished_move():
        raise RuntimeError(reason)
    loop = asyncio.get_running_loop()
    pending_events: dict[tuple[str, str], tuple[str, float]] = {}
    stop_event = stop_event or asyncio.Event()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:  # Windows fallback
            pass

    redis_pool = await job_queue.connect()
    cooldowns = FailureCooldownTracker()
    manager = RootWatchManager(
        loop=loop,
        pending_events=pending_events,
        cooldowns=cooldowns,
    )

    async def _sync_from_db() -> None:
        try:
            async with AsyncSessionLocal() as db:
                roots = list(
                    (
                        await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))
                    ).all()
                )
            # In a thread, as it asks the disk: a network folder may be slow to answer.
            await asyncio.to_thread(manager.sync_roots, roots)
            back = manager.take_returned()
            try:
                while back:
                    await redis_pool.enqueue_job("reconcile_root_job", back[0])
                    back.pop(0)
            finally:
                manager.put_back(back)
        except Exception as exc:
            logger.warning("Watcher root sync failed (will retry): %s", exc)

    await _sync_from_db()
    last_root_sync = time.monotonic()
    syncing: asyncio.Task[None] | None = None
    await activity.record("start of the folder watcher")

    try:
        while not stop_event.is_set():
            now = time.monotonic()
            if now - last_root_sync >= ROOT_SYNC_INTERVAL_SECONDS and (
                syncing is None or syncing.done()
            ):
                # Beside the loop, so a folder that does not answer holds up no one's changes.
                syncing = asyncio.create_task(_sync_from_db())
                last_root_sync = now

            await _queue_ready(redis_pool, pending_events, cooldowns, now)
            await asyncio.sleep(1.0)
    finally:
        if syncing is not None:
            await asyncio.wait([syncing], timeout=5)
        manager.stop_all()
        await redis_pool.aclose()
        await activity.record("stop of the folder watcher")


if __name__ == "__main__":
    from app import log_lines

    log_lines.set_up("watcher")
    asyncio.run(run_watcher_daemon())
