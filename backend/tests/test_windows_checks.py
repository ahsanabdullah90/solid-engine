"""What an audit could not show on Linux, tried on Windows with made-up files.

Most of it runs in the ordinary Windows job. What needs a second drive, a small drive or a
database is skipped there and run by hand: see .github/scripts/windows_checks.py.
"""

from __future__ import annotations

import os
import stat
import string
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_supervisor_processes import BACKEND

from app.modules.backups import earlier, sealed_copies
from app.modules.backups import place as backup_place
from app.modules.backups import runner as backup_runner
from app.modules.vault import personal_vault as vault
from app.services import executor, folder_guard, long_run
from app.services.hashing import compute_sha256, openable_path

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows only")

SECOND = os.getenv("SOLID_SECOND_DRIVE", "")  # a folder on another real drive
SMALL = os.getenv("SOLID_SMALL_DRIVE", "")  # a folder on a drive of its own that may be filled
second_drive = pytest.mark.skipif(not SECOND, reason="needs SOLID_SECOND_DRIVE")
small_drive = pytest.mark.skipif(not SMALL, reason="needs SOLID_SMALL_DRIVE")

CONTENT = b"made-up content, the only copy " * 100_000  # about 3 MB
PASSPHRASE = "a made-up passphrase"

# Run in a process of its own: does one thing and stands still at the named step until ended.
CHILD = """
import os, sys, time, shutil, subprocess
from pathlib import Path

def wait():
    print("here", flush=True)
    time.sleep(600)
"""


def _cut(body: str, *args: object) -> None:
    """Run `body` until it stands still, then end it and every program it started."""
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD + body, *map(str, args)],
        cwd=BACKEND,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout
        said = child.stdout.readline().strip()
        while said and said != "here":
            said = child.stdout.readline().strip()
        assert said == "here", "the step was never reached"
    finally:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(child.pid)], check=False, capture_output=True
        )
        child.wait(30)


def _files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _elsewhere(tmp_path: Path, drive: str) -> Path:
    if not drive:
        return tmp_path / "there"
    folder = Path(drive) / uuid.uuid4().hex[:8]
    folder.mkdir(parents=True)
    return folder


# --------------------------------------------------------------------------- moves

MOVE = """
from app.services import executor

source, target, where, other = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
real_rename, real_copy, real_remove = executor.rename_new, shutil.copy2, executor._remove_read_only_too

def rename(a, b):
    first = Path(str(a)).name == source.name
    if first and where == "before the rename":
        wait()
    if first and other == "pretend":
        raise OSError("another drive")
    real_rename(a, b)
    if first and where == "after the rename":
        wait()
    if not first and where == "named, original still there":
        wait()

def copy(a, b):
    if where == "while copying":
        Path(b).write_bytes(Path(a).read_bytes()[:1000])
        wait()
    real_copy(a, b)
    if where == "copied, not yet named":
        wait()

def remove(path):
    real_remove(path)
    if Path(str(path)).name == source.name and where == "original removed":
        wait()

executor.rename_new, executor.shutil.copy2, executor._remove_read_only_too = rename, copy, remove
executor._verified_move(source, target)
"""


def _a_file(folder: Path, name: str = "report.pdf", read_only: bool = False) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(CONTENT)
    if read_only:
        os.chmod(path, stat.S_IREAD)
    return path


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize(
    "where",
    ["while copying", "copied, not yet named", "named, original still there", "original removed"],
)
def test_a_move_to_another_drive_cut_at_each_step(
    tmp_path: Path, where: str, read_only: bool
) -> None:
    source = _a_file(tmp_path / "here", read_only=read_only)
    target = _elsewhere(tmp_path, SECOND) / "report.pdf"

    _cut(MOVE, source, target, where, "real" if SECOND else "pretend")

    whole = [p for p in (source, target) if p.exists()]
    assert whole and all(p.read_bytes() == CONTENT for p in whole), "whole at one place at least"
    if where in ("while copying", "copied, not yet named"):
        assert not target.exists()  # only under a name the app never reads
    if where == "original removed":
        assert not source.exists()


@pytest.mark.parametrize("where", ["before the rename", "after the rename"])
def test_a_move_on_one_drive_cut_leaves_one_name(tmp_path: Path, where: str) -> None:
    source = _a_file(tmp_path / "here")
    target = tmp_path / "there" / "report.pdf"
    target.parent.mkdir()

    _cut(MOVE, source, target, where, "real")

    assert [p.exists() for p in (source, target)].count(True) == 1
    assert (source if source.exists() else target).read_bytes() == CONTENT


@contextmanager
def _held_as_word_holds_it(path: Path) -> Iterator[None]:
    """Open for reading and writing, and others may only read it: no rename, no removal."""
    import ctypes

    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(path), 0xC0000000, 1, None, 3, 0, None)
    assert handle and handle != ctypes.c_void_p(-1).value
    try:
        yield
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


@pytest.mark.parametrize("other_drive", [False, True])
def test_a_file_open_in_another_program_is_not_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other_drive: bool
) -> None:
    if other_drive and not SECOND:
        pytest.skip("needs SOLID_SECOND_DRIVE")
    source = _a_file(tmp_path / "here", "letter.docx")
    target = _elsewhere(tmp_path, SECOND if other_drive else "") / "letter.docx"
    monkeypatch.setattr(executor.time, "sleep", lambda _: None)

    with _held_as_word_holds_it(source), pytest.raises(executor.SafeExecutionError):
        executor._verified_move(source, target)

    assert source.read_bytes() == CONTENT
    assert _files(target.parent) == []  # no second copy and no half file


def _fill(drive: Path, leave: int) -> Path:
    """Fill the small drive until about `leave` bytes are free."""
    import shutil

    filler = drive / f"filler-{uuid.uuid4().hex[:8]}"
    with filler.open("wb") as handle:
        while (room := shutil.disk_usage(drive).free - leave) > 4096:
            try:
                handle.write(b"\0" * min(room, 1024 * 1024))
                handle.flush()
            except OSError:
                break
    return filler


@small_drive
@pytest.mark.parametrize("leave", [0, len(CONTENT) // 2], ids=["at the start", "in the middle"])
def test_a_move_onto_a_full_drive_keeps_the_original(tmp_path: Path, leave: int) -> None:
    source = _a_file(tmp_path / "here")
    folder = _elsewhere(tmp_path, SMALL)
    filler = _fill(Path(SMALL), leave)
    try:
        with pytest.raises(executor.SafeExecutionError):
            executor._verified_move(source, folder / "report.pdf")
        assert source.read_bytes() == CONTENT
        assert _files(folder) == []  # no half file
    finally:
        filler.unlink()


# --------------------------------------------------------------------------- the vault

SEAL = """
from app.modules.vault import personal_vault as vault

source, root, where = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
real_replace = os.replace

def replace(a, b):
    if str(a).endswith(".sldvlt.tmp") and where == "while sealing":
        wait()
    real_replace(a, b)

vault.os.replace = replace
sealed = vault.seal_copy_on_disk(source, root, "AES_256_GCM", "a made-up passphrase")
if where == "sealed, original not moved":
    wait()
vault.set_original_aside(source, Path(sealed["quarantined_original_path"]), sealed["plaintext_sha256"])
if where == "original moved":
    wait()
"""


@pytest.mark.parametrize("where", ["while sealing", "sealed, original not moved", "original moved"])
def test_sealing_a_read_only_file_cut_at_each_step(tmp_path: Path, where: str) -> None:
    root = tmp_path / "private"
    source = _a_file(root, "scan.pdf", read_only=True)

    _cut(SEAL, source, root, where)

    aside = list((root / ".solid_quarantine" / "vault_originals").glob("*scan.pdf"))
    readable = [p for p in [source, *aside] if p.exists()]
    assert len(readable) == 1 and readable[0].read_bytes() == CONTENT
    assert not readable[0].stat().st_mode & stat.S_IWRITE  # still read-only
    assert source.exists() == (where != "original moved")
    for sealed in (root / ".solid_vault").glob("*.sldvlt"):  # a finished sealed copy opens
        opened = vault.unseal_path_on_disk(sealed, tmp_path / "check.pdf", passphrase=PASSPHRASE)
        assert Path(opened["restored_path"]).read_bytes() == CONTENT


UNSEAL = """
from app.modules.vault import personal_vault as vault

sealed, target, where = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
real_name = vault._give_name

def give_name(tmp, dest):
    if where == "decrypted, not yet named":
        wait()
    real_name(tmp, dest)
    if where == "named":
        wait()

vault._give_name = give_name
vault.unseal_path_on_disk(
    sealed, target, passphrase="a made-up passphrase", temp=vault.readable_temp(target)  # as the app
)
"""


@pytest.mark.parametrize("where", ["decrypted, not yet named", "named"])
def test_unsealing_cut_at_each_step(tmp_path: Path, where: str) -> None:
    root = tmp_path / "private"
    source = _a_file(root, "scan.pdf", read_only=True)
    sealed = vault.seal_copy_on_disk(source, root, "AES_256_GCM", PASSPHRASE)
    target = tmp_path / "out" / "scan.pdf"

    _cut(UNSEAL, sealed["vault_path"], target, where)

    assert source.read_bytes() == CONTENT
    assert target.exists() == (where == "named")
    if target.exists():
        assert target.read_bytes() == CONTENT
    assert all(n == "scan.pdf" or n.endswith(".solid_tmp") for n in _files(target.parent))
    again = vault.unseal_path_on_disk(
        Path(sealed["vault_path"]), tmp_path / "again.pdf", passphrase=PASSPHRASE
    )
    assert Path(again["restored_path"]).read_bytes() == CONTENT


# --------------------------------------------------------------- other spellings of a folder


@contextmanager
def _subst(folder: Path) -> Iterator[Path]:
    """The folder under a drive letter of its own."""
    free = next(x for x in reversed(string.ascii_uppercase) if not os.path.exists(f"{x}:\\"))
    subprocess.run(["subst", f"{free}:", str(folder)], check=True)
    try:
        yield Path(f"{free}:\\")
    finally:
        subprocess.run(["subst", f"{free}:", "/D"], check=True)


@contextmanager
def _spelled(folder: Path, how: str) -> Iterator[str]:
    if how == "drive letter":
        with _subst(folder) as letter:
            yield str(letter)
    elif how == "junction":
        link = folder.parent / f"link-{uuid.uuid4().hex[:8]}"
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(folder)], check=True, capture_output=True
        )
        try:
            yield str(link)
        finally:
            os.rmdir(link)  # the link itself, not what it leads to
    elif how == "other case":
        yield str(folder).swapcase()
    elif how == "long form":
        yield "\\\\?\\" + str(folder)
    else:  # a network path to this computer
        drive, rest = str(folder).split(":", 1)
        share = f"\\\\localhost\\{drive}${rest}"
        if not os.path.isdir(share):
            pytest.skip("this computer offers no administrative share")
        yield share


SPELLINGS = ["drive letter", "junction", "other case", "long form", "network path"]


@pytest.mark.parametrize("how", SPELLINGS)
def test_a_protected_folder_is_refused_however_it_is_written(tmp_path: Path, how: str) -> None:
    protected = tmp_path / "App Data"
    (protected / "inner").mkdir(parents=True)
    with _spelled(protected, how) as said:
        folder = storage_full_path(said)
        assert folder_guard.unsafe_folder_reason(folder, [protected]) is not None
        assert folder_guard.unsafe_folder_reason(folder / "inner", [protected]) is not None
        assert folder_guard.project_folder_refusal(said, [protected]) is not None
        # and the other way round: the protected place written that way
        assert folder_guard.unsafe_folder_reason(protected / "inner", [folder]) is not None


def storage_full_path(said: str) -> Path:
    from app.services.storage_places import full_path

    folder = full_path(said)
    assert folder is not None
    return folder


class _Watched:
    def __init__(self, roots: list[Any]) -> None:
        self.roots = roots

    async def scalars(self, _: object) -> Any:
        return SimpleNamespace(all=lambda: self.roots)


@pytest.mark.parametrize("how", SPELLINGS)
@pytest.mark.parametrize("which", ["the app", "the data", "a watched folder"])
async def test_the_backup_place_is_refused_however_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str, how: str
) -> None:
    app, data, watched = tmp_path / "app", tmp_path / "data", tmp_path / "watched"
    for folder in (app, data, watched):
        folder.mkdir()
    monkeypatch.setattr(backup_place, "APP_ROOT", app)
    monkeypatch.setattr(backup_place, "DATA_HOME", data)
    db = _Watched([SimpleNamespace(name="w", root_path=str(watched.resolve()))])
    chosen = {"the app": app, "the data": data, "a watched folder": watched}[which]

    with _spelled(chosen, how) as said, pytest.raises(backup_place.BackupPlaceError):
        await backup_place.validate_backup_target(db, said)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- the folder backup

NAMES = ["a.txt", "b.txt", "c.bin"]
OLD = 1_600_000_000.0


def _version(name: str, which: str) -> bytes:
    text = f"{which} version of {name}\n".encode()
    return text * (200_000 if name.endswith(".bin") else 1)  # c.bin takes a while to copy


def _write_all(src: Path, which: str, when: float) -> None:
    src.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        (src / name).write_bytes(_version(name, which))
        os.utime(src / name, (when, when))


def _back_up(src: Path, place: Path) -> dict[str, Any]:
    return backup_runner.mirror_project_folder(src, str(place), "docs", method="robocopy")


def _held(place: Path) -> set[bytes]:
    return {p.read_bytes() for p in place.rglob("*") if p.is_file()}


BACKUP = """
from app.modules.backups import earlier, runner
from app.services import long_run

src, place, where = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
real_rename, real_put_back, real_run = os.rename, earlier.put_back, long_run.run
moved = []

def rename(a, b):
    real_rename(a, b)
    moved.append(b)
    if where == "one moved aside" and len(moved) == 1:
        wait()

def put_back(*args):
    if moved and where == "copied, not tidied":
        wait()
    return real_put_back(*args)

def run(cmd, **kwargs):
    if where == "all moved aside, nothing copied":
        wait()
    if where == "half way through robocopy":
        tool = subprocess.Popen([*cmd, "/IPG:500"], stdout=subprocess.DEVNULL)
        big = Path(cmd[2]) / "c.bin"
        while not big.exists() and tool.poll() is None:
            time.sleep(0.01)
        assert tool.poll() is None, "robocopy ended too soon to be cut"
        wait()
    return real_run(cmd, **kwargs)

os.rename, earlier.put_back, long_run.run = rename, put_back, run
runner.mirror_project_folder(src, place, "docs", method="robocopy")
"""


@pytest.mark.parametrize(
    "where",
    [
        "one moved aside",
        "all moved aside, nothing copied",
        "half way through robocopy",
        "copied, not tidied",
    ],
)
def test_a_folder_backup_cut_at_each_step_loses_no_earlier_version(
    tmp_path: Path, where: str
) -> None:
    src, place = tmp_path / "Docs", tmp_path / "Stick"
    place.mkdir()
    _write_all(src, "first", OLD)
    assert _back_up(src, place)["status"] == "ok"
    _write_all(src, "second", OLD + 100)

    _cut(BACKUP, src, place, where)
    assert {_version(n, "first") for n in NAMES} <= _held(place)

    result = _back_up(src, place)

    assert result["status"] == "ok", result
    for name in NAMES:
        assert (place / "projects" / "docs" / name).read_bytes() == _version(name, "second")
    assert {_version(n, "first") for n in NAMES} <= _held(place)


@small_drive
def test_a_drive_that_robocopy_fills_keeps_every_earlier_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, place = tmp_path / "Docs", _elsewhere(tmp_path, SMALL)
    _write_all(src, "first", OLD)
    assert _back_up(src, place)["status"] == "ok"
    _write_all(src, "second", OLD + 100)
    monkeypatch.setattr(earlier, "check_room", lambda *_: None)  # robocopy itself meets the end
    filler = _fill(Path(SMALL), 1024 * 1024)
    try:
        result = _back_up(src, place)

        assert result["status"] == "failed", result
        assert {_version(n, "first") for n in NAMES} <= _held(place)
        for name in NAMES:  # under its own name a whole file, old or new, or none
            copy = place / "projects" / "docs" / name
            if copy.exists():
                assert copy.read_bytes() in (_version(name, "first"), _version(name, "second"))
    finally:
        filler.unlink()


# --------------------------------------------------------------------------- a drive unplugged

UNPLUG = os.getenv("SOLID_UNPLUG_VHD", "")  # the virtual disk behind SOLID_UNPLUG_DRIVE
UNPLUG_DRIVE = os.getenv("SOLID_UNPLUG_DRIVE", "")


def _diskpart(*lines: str) -> None:
    subprocess.run(
        ["diskpart"], input="\n".join([*lines, "exit"]), check=True, text=True, capture_output=True
    )


@pytest.mark.skipif(
    not (UNPLUG and UNPLUG_DRIVE and os.getenv("RUN_DB_TESTS") == "1"),
    reason="needs a drive to unplug and a database",
)
async def test_a_watched_drive_unplugged_and_back_drops_nothing() -> None:
    from fresh_database import empty_tables
    from sqlalchemy import select

    from app.db.models import Asset, WatchedRoot
    from app.db.session import AsyncSessionLocal, engine
    from app.watcher.reconciler import reconcile_root

    await empty_tables()
    folder = Path(UNPLUG_DRIVE) / "watched"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("one.txt", "two.txt", "three.txt"):
        (folder / name).write_text(f"made-up {name}", encoding="utf-8")

    async def records(db: Any) -> dict[str, tuple[Any, str]]:
        rows = await db.scalars(select(Asset))
        return {a.full_path: (a.id, str(a.status)) for a in rows}

    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="stick", root_path=str(folder))
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        before = await records(db)
        assert len(before) == 3
        away = f'select vdisk file="{UNPLUG}"'
        _diskpart(away, "detach vdisk")
        try:
            assert not folder.exists()
            await reconcile_root(db, root)
            assert set(await records(db)) == set(before)  # none dropped
        finally:
            _diskpart(away, "attach vdisk")
        assert folder.exists(), "the drive came back under another letter"
        await reconcile_root(db, root)
        assert await records(db) == before  # the same records, none new, all as they were
    await engine.dispose()


@pytest.mark.skipif(
    not (UNPLUG and UNPLUG_DRIVE and os.getenv("RUN_DB_TESTS") == "1"),
    reason="needs a drive to unplug and a database",
)
async def test_switching_a_folder_on_while_its_drive_is_away_and_after() -> None:
    """The app starts with the drive out, then the drive comes back."""
    from fresh_database import empty_tables

    from app.db.models import WatchedRoot
    from app.db.session import AsyncSessionLocal, engine

    await empty_tables()
    folder = Path(UNPLUG_DRIVE) / "watched-again"
    folder.mkdir(parents=True, exist_ok=True)
    away = f'select vdisk file="{UNPLUG}"'
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="stick", root_path=str(folder))
        db.add(root)
        await db.commit()
        _diskpart(away, "detach vdisk")
        try:
            paused = await folder_guard.pause_unsafe_roots(db)
            print(f"paused at a start without the drive: {bool(paused)}")
            switch_on = getattr(folder_guard, "switch_on_refusal", None)
            if switch_on:  # a folder that is only away may be switched on
                assert await switch_on(db, folder) is None
        finally:
            _diskpart(away, "attach vdisk")
        assert folder.is_dir()
        assert await folder_guard.pause_unsafe_roots(db) == []
        if switch_on:
            assert await switch_on(db, folder) is None
    await engine.dispose()


@pytest.mark.skipif(not (UNPLUG and UNPLUG_DRIVE), reason="needs a drive to unplug")
@pytest.mark.parametrize("seen_away", [False, True], ids=["back at once", "seen while away"])
@pytest.mark.parametrize("polling", [False, True], ids=["native", "polling"])
async def test_live_watching_after_a_drive_is_unplugged_and_back(
    polling: bool, seen_away: bool, tmp_path: Path
) -> None:
    import asyncio

    from app.watcher.daemon import RootWatchManager

    def root_at(folder: Path) -> SimpleNamespace:
        folder.mkdir(parents=True)
        return SimpleNamespace(
            id=uuid.uuid4(),
            root_path=str(folder),
            ignore_globs=[],
            enabled=True,
            use_polling=polling,
            poll_interval_seconds=1,
            processing_level="full",
            folder_levels={},
        )

    pulled = root_at(Path(UNPLUG_DRIVE) / f"live-{uuid.uuid4().hex[:8]}")
    stays = root_at(tmp_path / "stays")
    pending: dict[tuple[str, str], tuple[str, float]] = {}
    manager = RootWatchManager(loop=asyncio.get_running_loop(), pending_events=pending)
    away = f'select vdisk file="{UNPLUG}"'

    async def seen(root: SimpleNamespace, name: str) -> bool:
        (Path(root.root_path) / name).write_text("made-up", encoding="utf-8")
        for _ in range(100):
            if any(path.endswith(name) for _, path in pending):
                return True
            await asyncio.sleep(0.1)
        return False

    try:
        manager.sync_roots([pulled, stays])
        assert await seen(pulled, "before.txt")
        for _ in range(2):  # nothing wrong: the watches stay, and no scan is asked for
            assert manager.sync_roots([pulled, stays])["added"] == 0
            assert manager.take_returned() == []
        _diskpart(away, "detach vdisk")
        try:
            await asyncio.sleep(3)
            if seen_away:
                manager.sync_roots([pulled, stays])
                assert await seen(stays, "while-away.txt")
        finally:
            _diskpart(away, "attach vdisk")
        await asyncio.sleep(3)
        manager.sync_roots([pulled, stays])
        assert manager.take_returned() == [str(pulled.id)]
        assert await seen(pulled, "after.txt"), "changes are no longer seen"
        assert await seen(stays, "stays-after.txt")
    finally:
        manager.stop_all()


# --------------------------------------------------------------------------- sealed originals

ASIDE = ".solid_quarantine/vault_originals"


def test_robocopy_takes_no_readable_original_of_a_sealed_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, place = tmp_path / "Docs", tmp_path / "Stick"
    place.mkdir()
    deep = "/".join(f"a folder with a rather long name {i}" for i in range(9))
    kept = [
        "vault_originals/a folder of the owner.txt",
        ".solid_vault/1.sldvlt",
        f"{deep}/a file deep down.txt",
    ]
    left = [f"{ASIDE}/1_salary.txt", f"inner/{ASIDE}/2_salary.txt", f"{deep}/{ASIDE}/3_a.txt"]
    # Sealed after the list for robocopy was made, into folders that had no such place yet.
    late = [f"later/{ASIDE}/4_salary.txt"]

    def write(rel: str) -> None:
        path = openable_path(src / rel, always=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("made up")

    for rel in [*kept, *left]:
        write(rel)
    (src / "later").mkdir()
    real_run = long_run.run

    def seal_then_copy(cmd: list[str], **kwargs: Any) -> Any:
        for rel in late:
            write(rel)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(long_run, "run", seal_then_copy)
    result = backup_runner.mirror_project_folder(
        src, str(place), "docs", method="robocopy", watched=[str(src), str(src / "later")]
    )

    assert result["status"] == "ok", result
    copy = openable_path(place / "projects" / "docs", always=True)
    held = sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file())
    assert held == sorted(kept)


def test_a_read_only_copy_at_a_long_path_is_found_and_removed(tmp_path: Path) -> None:
    deep = "/".join(f"a folder with a rather long name {i}" for i in range(9))
    src, own = tmp_path / "Docs", tmp_path / "Stick"
    copy = openable_path(own / "roots" / "docs" / deep / "salary.txt", always=True)
    copy.parent.mkdir(parents=True)
    copy.write_text("made up")
    copy.chmod(stat.S_IREAD)
    sha = compute_sha256(copy)
    assert sha
    sealed = sealed_copies.Sealed(
        "item", src / deep / "salary.txt", src / ".solid_vault" / "item.sldvlt", sha, "0" * 64
    )
    folders = [{"path": str(src), "section": "roots", "slug": "docs"}]

    (found,) = sealed_copies.find(own, folders, sealed)
    sealed_copies.remove(own, found)

    assert not copy.exists()
