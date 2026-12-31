"""Long paths, locked files and unreadable folders give clear results instead of silent skips."""

from __future__ import annotations

import errno
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.sorting import nodes
from app.services import approvals, executor, hashing
from app.services.executor import SafeExecutionError
from app.watcher import reconciler


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executor, "LOCK_RETRY_SECONDS", 0)


# ------------------------------------------------------------------ long paths


@pytest.mark.parametrize(
    ("plain", "long_form"),
    [
        ("C:\\Users\\me\\a.txt", "\\\\?\\C:\\Users\\me\\a.txt"),
        ("\\\\server\\share\\a.txt", "\\\\?\\UNC\\server\\share\\a.txt"),
        ("\\\\?\\C:\\a.txt", "\\\\?\\C:\\a.txt"),
    ],
)
def test_windows_long_form_covers_drives_and_network_shares(plain: str, long_form: str) -> None:
    assert hashing.windows_long_form(plain) == long_form


def test_openable_path_leaves_short_paths_alone(tmp_path: Path) -> None:
    assert hashing.openable_path(tmp_path / "a.txt") == tmp_path / "a.txt"


def _long_folder(base: Path) -> Path:
    deep = base
    for _ in range(4):
        deep = deep / ("a_long_folder_name_" * 5)
    hashing.openable_path(deep, always=True).mkdir(parents=True)
    return deep


def test_long_files_are_found_hashed_and_moved(tmp_path: Path) -> None:
    deep = _long_folder(tmp_path)
    src = deep / "file.txt"
    assert len(str(src)) > 260
    hashing.openable_path(src).write_bytes(b"content")

    found, _ = reconciler._walk_root_files(tmp_path, [], False)
    assert [path for path, _ in found] == [src]  # the plain path, never the long form
    assert hashing.compute_fast_hash(src) and hashing.compute_sha256(src)

    dest = deep / "sorted" / "file.txt"
    before, after = executor._verified_move(src, dest)
    assert before == after
    assert hashing.openable_path(dest).read_bytes() == b"content"
    assert not hashing.openable_path(src).exists()


def test_a_long_destination_that_exists_is_never_overwritten(tmp_path: Path) -> None:
    taken = _long_folder(tmp_path) / "file.txt"
    hashing.openable_path(taken).write_bytes(b"already here")
    assert executor._unique_destination(taken).name == "file_1.txt"
    src = tmp_path / "file.txt"
    src.write_bytes(b"new")
    with pytest.raises(SafeExecutionError, match="already exists"):
        executor._verified_move(src, taken)
    assert hashing.openable_path(taken).read_bytes() == b"already here"


# ------------------------------------------------------------------ locked files


def _locked(*args: object, **kwargs: object) -> None:
    raise PermissionError(errno.EACCES, "file is open in another program")


def test_a_locked_file_stays_with_a_clear_error_and_no_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "open.docx"
    src.write_bytes(b"data")
    dest = tmp_path / "sorted" / "open.docx"
    monkeypatch.setattr(executor, "rename_new", _locked)
    with pytest.raises(SafeExecutionError, match=r"'open\.docx'.*open in another program"):
        executor._verified_move(src, dest)
    assert src.read_bytes() == b"data"
    assert list(dest.parent.iterdir()) == []


def test_a_briefly_locked_file_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src = tmp_path / "a.txt"
    src.write_bytes(b"data")
    real, calls = executor.rename_new, []

    def once_locked(a: Any, b: Any) -> None:
        calls.append(a)
        if len(calls) == 1:
            _locked()
        real(a, b)

    monkeypatch.setattr(executor, "rename_new", once_locked)
    executor._verified_move(src, tmp_path / "b.txt")
    assert len(calls) == 2 and (tmp_path / "b.txt").read_bytes() == b"data"


def _other_drive(monkeypatch: pytest.MonkeyPatch, src: Path) -> None:
    real = executor.rename_new

    def replace(a: Any, b: Any) -> None:
        if Path(a) == src:
            raise OSError(errno.EXDEV, "different drive")
        real(a, b)

    monkeypatch.setattr(executor, "rename_new", replace)


def test_move_to_another_drive_takes_back_its_copy_when_the_original_is_locked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src, dest = tmp_path / "a.txt", tmp_path / "other" / "a.txt"
    src.write_bytes(b"data")
    _other_drive(monkeypatch, src)
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self == src:
            _locked()
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(SafeExecutionError, match="original is still in its place"):
        executor._verified_move(src, dest)
    assert src.read_bytes() == b"data"
    assert list(dest.parent.iterdir()) == []


def test_move_to_another_drive_still_works(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    src, dest = tmp_path / "a.txt", tmp_path / "other" / "a.txt"
    src.write_bytes(b"data")
    _other_drive(monkeypatch, src)
    executor._verified_move(src, dest)
    assert dest.read_bytes() == b"data" and not src.exists()


async def test_a_failed_approved_move_marks_the_proposal_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"x")
    proposal = SimpleNamespace(
        id=uuid.uuid4(),
        asset_id=uuid.uuid4(),
        action_type=nodes.ProposalActionType.MOVE,
        payload={
            "file_sha256": hashing.compute_sha256(f),
            "destination_path": str(tmp_path / "x" / "a.txt"),
        },
        reason=None,
        status=nodes.ProposalStatus.PROPOSED,
        decided_at=None,
    )
    asset = SimpleNamespace(id=proposal.asset_id, full_path=str(f))

    class FakeDB:
        async def get(self, model: object, key: object) -> Any:
            return proposal if model is nodes.ActionProposal else asset

        async def execute(self, statement: object) -> Any:
            return SimpleNamespace(rowcount=1)  # the answer was taken

        async def scalar(self, statement: object) -> None:
            return None  # no move left pending

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    class Session:
        async def __aenter__(self) -> FakeDB:
            return FakeDB()

        async def __aexit__(self, *exc: object) -> None:
            return None

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise SafeExecutionError("Could not move 'a.txt'")

    async def allowed(*args: Any) -> bool:
        return False  # the folder check has its own tests

    monkeypatch.setattr(approvals, "destination_refused", allowed)
    monkeypatch.setattr(approvals, "AsyncSessionLocal", Session)
    monkeypatch.setattr(approvals.SafeExecutor, "move_asset", refuse)
    result = await nodes.execute_approved_node(
        {"proposal_id": str(proposal.id), "human_decision": {"approved": True}}
    )
    assert result == {"final_status": "MOVE_FAILED", "move_error": "Could not move 'a.txt'"}
    assert proposal.status == nodes.ProposalStatus.FAILED


# ------------------------------------------------------------------ scans


def test_unreadable_folder_is_reported_not_silently_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_walk(path: Path, onerror: Any = None) -> Any:
        onerror(PermissionError(errno.EACCES, "access denied", str(path / "private")))
        return iter(())

    monkeypatch.setattr(reconciler.os, "walk", fake_walk)
    unreadable: list[tuple[Path, str]] = []
    found, _ = reconciler._walk_root_files(tmp_path, [], False, unreadable=unreadable)
    assert found == []
    assert unreadable == [(tmp_path / "private", "access denied")]
