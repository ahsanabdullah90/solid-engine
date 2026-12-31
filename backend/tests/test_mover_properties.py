"""Property tests for the file mover and quarantine: no move, copy, failure or undo loses a file.

Hypothesis makes up the names, contents and what is already in the way; the files are real.
"""

from __future__ import annotations

import asyncio
import errno
import os
import tempfile
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.services import executor
from app.services.executor import MoveConflictPolicy, SafeExecutionError, SafeExecutor

# Characters every file system accepts, with spaces, dots and Urdu among them.
_EDGE = "abcXYZ019_-()اردو"
_INNER = _EDGE + " ."
names = st.builds(
    lambda a, middle, b, ext: f"f{a}{middle}{b}{ext}",
    st.sampled_from(_EDGE),
    st.text(_INNER, max_size=30),
    st.sampled_from(_EDGE),
    st.sampled_from(["", ".txt", ".PDF", ".tar.gz"]),
)
contents = st.binary(max_size=300)
in_the_way = st.lists(contents, max_size=3)
policies = st.sampled_from(list(MoveConflictPolicy))
many = settings(max_examples=40, deadline=None)


class FakeSession:
    """The few database calls the mover makes, kept in memory."""

    def __init__(self, *rows: Any) -> None:
        self.rows: dict[tuple[type, uuid.UUID], Any] = {(type(r), r.id): r for r in rows}
        self.logs: list[AuditLog] = []

    async def get(self, model: type, key: uuid.UUID, **_: Any) -> Any:
        return self.rows.get((model, key))

    def add(self, row: AuditLog) -> None:
        row.id = row.id or uuid.uuid4()
        self.rows[(type(row), row.id)] = row
        self.logs.append(row)

    async def commit(self) -> None:
        return None

    async def execute(self, statement: Any) -> None:
        return None

    async def scalars(self, statement: Any) -> list[Any]:
        return []  # no other record sits on any path

    async def flush(self) -> None:
        return None

    async def refresh(self, row: Any) -> None:
        return None


def said_not_done(db: FakeSession) -> bool:
    """Every entry written for a failed move says it did not happen, and none can be undone."""
    return all(log.action_type.endswith("_NOT_DONE") and not log.reversible for log in db.logs)


def files_under(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


@contextmanager
def watched_folder(name: str, data: bytes) -> Iterator[tuple[Path, Asset, FakeSession]]:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        source = folder / "in" / name
        source.parent.mkdir()
        source.write_bytes(data)
        root = WatchedRoot(id=uuid.uuid4(), root_path=str(folder))
        asset = Asset(
            id=uuid.uuid4(),
            root_id=root.id,
            full_path=str(source),
            filename=name,
            ext=source.suffix.lower(),
            status=AssetStatus.INDEXED,
        )
        yield folder, asset, FakeSession(root, asset)


def put_in_the_way(dest: Path, blockers: list[bytes]) -> None:
    """Files already using the wanted name, then the numbered names after it."""
    dest.parent.mkdir(exist_ok=True)
    for number, data in enumerate(blockers):
        suffix = f"_{number}" if number else ""
        dest.with_name(f"{dest.stem}{suffix}{dest.suffix}").write_bytes(data)


@many
@given(name=names, data=contents, blockers=in_the_way, policy=policies)
def test_a_move_never_loses_or_overwrites_a_file(
    name: str, data: bytes, blockers: list[bytes], policy: MoveConflictPolicy
) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        dest = folder / "out" / name
        put_in_the_way(dest, blockers)
        before = files_under(folder)

        log = asyncio.run(SafeExecutor.move_asset(db, asset, dest, conflict_policy=policy))

        after = files_under(folder)
        assert Counter(after.values()) == Counter(before.values())
        assert Path(asset.full_path).read_bytes() == data
        if policy == MoveConflictPolicy.SKIP and blockers:
            assert log is None and after == before
        else:
            assert log is not None and log.sha256_before == log.sha256_after
            assert f"in/{name}" not in after
        if policy == MoveConflictPolicy.RENAME_NEW:
            untouched = {path: value for path, value in before.items() if path != f"in/{name}"}
            assert untouched.items() <= after.items()


@many
@given(name=names, data=contents, newcomer=st.none() | contents)
def test_quarantine_and_undo_keep_every_file(
    name: str, data: bytes, newcomer: bytes | None
) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        source = Path(asset.full_path)

        log = asyncio.run(SafeExecutor.quarantine_asset(db, asset))

        held = Path(asset.full_path)
        assert not source.exists() and held.read_bytes() == data
        assert held.relative_to(folder).parts[0] == ".solid_quarantine"
        assert asset.status == AssetStatus.QUARANTINED

        if newcomer is not None:  # another file has taken the old name meanwhile
            source.write_bytes(newcomer)
            with pytest.raises(SafeExecutionError, match="another file"):
                asyncio.run(SafeExecutor.rollback_audit_log(db, log.id))
            assert source.read_bytes() == newcomer and held.read_bytes() == data
            source.rename(source.with_name("newcomer.bin"))
        asyncio.run(SafeExecutor.rollback_audit_log(db, log.id))

        restored = Path(asset.full_path)
        assert restored == source and restored.read_bytes() == data  # its own name, never another
        assert asset.status == AssetStatus.INDEXED and not held.exists()
        if newcomer is not None:
            assert source.with_name("newcomer.bin").read_bytes() == newcomer


def _other_drive(source: Path) -> Any:
    """os.replace as it behaves when the destination is on another drive."""
    real = executor.rename_new

    def replace(src: Any, dst: Any) -> None:
        if Path(src).name == source.name:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(src, dst)

    return replace


@many
@given(name=names, data=contents, blockers=in_the_way)
def test_a_move_to_another_drive_keeps_every_byte(
    name: str, data: bytes, blockers: list[bytes]
) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        dest = folder / "out" / name
        put_in_the_way(dest, blockers)
        before = files_under(folder)

        with mock.patch.object(executor, "rename_new", _other_drive(Path(asset.full_path))):
            asyncio.run(SafeExecutor.move_asset(db, asset, dest))

        after = files_under(folder)
        assert Counter(after.values()) == Counter(before.values())
        assert Path(asset.full_path).read_bytes() == data
        assert not [path for path in after if path.endswith(".solid_tmp")]


@many
@given(name=names, data=contents, damaged=contents)
def test_a_bad_copy_leaves_the_original_alone(name: str, data: bytes, damaged: bytes) -> None:
    damaged = data + b"!" + damaged  # always different from the original
    with watched_folder(name, data) as (folder, asset, db):
        source = Path(asset.full_path)
        before = files_under(folder)

        with (
            mock.patch.object(executor, "rename_new", _other_drive(source)),
            mock.patch.object(
                executor.shutil, "copy2", lambda _, dst: Path(dst).write_bytes(damaged)
            ),
            pytest.raises(SafeExecutionError),
        ):
            asyncio.run(SafeExecutor.quarantine_asset(db, asset))

        assert files_under(folder) == before
        assert asset.full_path == str(source) and said_not_done(db)


@many
@given(name=names, data=contents, failure=st.sampled_from([errno.EACCES, errno.ENOSPC, errno.EIO]))
def test_a_failed_move_changes_nothing(name: str, data: bytes, failure: int) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        source = Path(asset.full_path)
        before = files_under(folder)

        def fail(*_: Any) -> None:
            raise OSError(failure, os.strerror(failure))  # EACCES becomes PermissionError

        with (
            mock.patch.object(executor, "rename_new", fail),
            mock.patch.object(executor.shutil, "copy2", fail),
            mock.patch.object(executor.time, "sleep", lambda _: None),
            pytest.raises(SafeExecutionError),
        ):
            asyncio.run(SafeExecutor.move_asset(db, asset, folder / "out" / name))

        assert files_under(folder) == before
        assert asset.full_path == str(source) and said_not_done(db)


set_aside_policies = st.sampled_from(
    [MoveConflictPolicy.RENAME_EXISTING, MoveConflictPolicy.QUARANTINE_EXISTING]
)


@contextmanager
def _moves_fail(*sources: Path) -> Iterator[None]:
    """Moving any of these files fails as if another program held it."""
    real = executor.rename_new

    def replace(src: Any, dst: Any) -> None:
        if str(src) in {str(s) for s in sources} or Path(src) in sources:
            raise PermissionError(errno.EACCES, "locked")
        real(src, dst)

    with (
        mock.patch.object(executor, "rename_new", replace),
        mock.patch.object(executor.time, "sleep", lambda _: None),
    ):
        yield


@many
@given(name=names, data=contents, old=contents, policy=set_aside_policies)
def test_a_set_aside_file_goes_back_when_the_move_fails(
    name: str, data: bytes, old: bytes, policy: MoveConflictPolicy
) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        dest = folder / "out" / name
        put_in_the_way(dest, [old])
        before = files_under(folder)

        with _moves_fail(Path(asset.full_path)), pytest.raises(SafeExecutionError):
            asyncio.run(SafeExecutor.move_asset(db, asset, dest, conflict_policy=policy))

        assert files_under(folder) == before and said_not_done(db)


@many
@given(name=names, data=contents, old=contents, policy=set_aside_policies)
def test_a_set_aside_file_that_cannot_go_back_is_recorded_and_undoable(
    name: str, data: bytes, old: bytes, policy: MoveConflictPolicy
) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        dest = folder / "out" / name
        put_in_the_way(dest, [old])
        real = executor.rename_new

        def replace(src: Any, dst: Any) -> None:
            # The new file cannot move, and nothing can be moved back to where the old one was.
            if Path(src) == Path(asset.full_path) or Path(dst) == dest:
                raise PermissionError(errno.EACCES, "locked")
            real(src, dst)

        with (
            mock.patch.object(executor, "rename_new", replace),
            mock.patch.object(executor.time, "sleep", lambda _: None),
            pytest.raises(SafeExecutionError),
        ):
            asyncio.run(SafeExecutor.move_asset(db, asset, dest, conflict_policy=policy))

        [record] = [log for log in db.logs if log.reversible]
        assert record.reversible and record.source_path == str(dest)
        assert Path(record.dest_path).read_bytes() == old and not dest.exists()

        asyncio.run(SafeExecutor.rollback_audit_log(db, record.id))
        assert dest.read_bytes() == old and Path(asset.full_path).read_bytes() == data


@many
@given(name=names, data=contents, old=contents, policy=set_aside_policies)
def test_both_halves_of_a_replacing_move_can_be_undone(
    name: str, data: bytes, old: bytes, policy: MoveConflictPolicy
) -> None:
    with watched_folder(name, data) as (folder, asset, db):
        dest = folder / "out" / name
        put_in_the_way(dest, [old])
        before = files_under(folder)

        asyncio.run(SafeExecutor.move_asset(db, asset, dest, conflict_policy=policy))
        for record in reversed(list(db.logs)):
            if record.reversible and record.reverted_at is None:  # a pair goes back as one
                asyncio.run(SafeExecutor.rollback_audit_log(db, record.id))

        assert files_under(folder) == before
