"""A file that changed after the app moved it: refused at first, moved back only when asked."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import (
    SET_ASIDE,
    Stopped,
    _asset,
    _entries,
    _moved,
    _pair,
    _stop_at_move,
)
from test_move_journal import _change, _settle

from app.db.models import AssetStatus, AuditLog
from app.db.session import AsyncSessionLocal
from app.main import app
from app.services.executor import (
    ChangedSinceMove,
    MoveConflictPolicy,
    SafeExecutionError,
    SafeExecutor,
)
from app.services.hashing import compute_sha256

EDITED = "moved, then edited"


async def _undo(audit_id: uuid.UUID, *accept: str) -> AuditLog:
    async with AsyncSessionLocal() as db:
        return await SafeExecutor.rollback_audit_log(db, audit_id, accept_sha256=accept)


async def _edited_move(tmp_path: Path) -> tuple[uuid.UUID, Path, Path, uuid.UUID, str]:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    dest.write_text(EDITED, encoding="utf-8")
    return audit_id, source, dest, asset_id, str(compute_sha256(dest))


async def test_a_changed_file_is_refused_and_named_by_its_hash(tmp_path: Path) -> None:
    audit_id, source, dest, _, now = await _edited_move(tmp_path)

    with pytest.raises(ChangedSinceMove, match="File changed") as refused:
        await _undo(audit_id)

    assert refused.value.current_sha256 == now
    assert dest.exists() and not source.exists()
    assert await _entries("ROLLBACK") == []


async def test_asked_for_the_current_version_goes_back_and_the_entry_says_so(
    tmp_path: Path,
) -> None:
    audit_id, source, dest, asset_id, now = await _edited_move(tmp_path)

    undone = await _undo(audit_id, now)

    assert source.read_text(encoding="utf-8") == EDITED and not dest.exists()
    assert (undone.sha256_before, undone.sha256_after) == (now, now)
    assert undone.details["content_changed"] is True
    assert undone.details["sha256_at_move"] != now
    asset = await _asset(asset_id)
    assert Path(asset.full_path) == source.resolve()
    assert (asset.sha256, asset.status) == (now, AssetStatus.INDEXED)


async def test_an_unchanged_file_is_not_marked_as_changed(tmp_path: Path) -> None:
    audit_id, _, _, _ = await _moved(tmp_path)

    undone = await _undo(audit_id, "0" * 64)

    assert "content_changed" not in undone.details


async def test_a_file_edited_again_after_the_owner_looked_is_refused(tmp_path: Path) -> None:
    audit_id, _, dest, _, shown = await _edited_move(tmp_path)
    dest.write_text("edited once more", encoding="utf-8")

    with pytest.raises(ChangedSinceMove) as refused:
        await _undo(audit_id, shown)

    assert refused.value.current_sha256 == compute_sha256(dest)
    assert dest.exists()


async def test_a_taken_name_is_never_overwritten(tmp_path: Path) -> None:
    audit_id, source, dest, _, now = await _edited_move(tmp_path)
    source.write_text("a newcomer", encoding="utf-8")

    with pytest.raises(SafeExecutionError, match="another file is now at"):
        await _undo(audit_id, now)

    assert source.read_text(encoding="utf-8") == "a newcomer"
    assert dest.read_text(encoding="utf-8") == EDITED


async def test_a_file_a_scan_has_seen_change_is_left_to_be_read_again(tmp_path: Path) -> None:
    audit_id, _, _, asset_id, now = await _edited_move(tmp_path)
    await _change(asset_id, status=AssetStatus.NEW)  # what a scan does with changed content

    await _undo(audit_id, now)

    assert (await _asset(asset_id)).status == AssetStatus.NEW


@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_both_files_of_a_pair_changed_are_accepted_one_at_a_time(
    tmp_path: Path, policy: MoveConflictPolicy
) -> None:
    (move, aside), source, dest = await _pair(tmp_path, policy)
    dest.write_text(EDITED, encoding="utf-8")
    Path(aside.dest_path).write_text("was here, then edited", encoding="utf-8")
    accept: list[str] = []
    for _ in range(2):
        with pytest.raises(ChangedSinceMove) as refused:
            await _undo(move.id, *accept)
        accept.append(refused.value.current_sha256)
        assert not source.exists()  # nothing moves until both are accepted

    await _undo(move.id, *accept)

    assert source.read_text(encoding="utf-8") == EDITED
    assert dest.read_text(encoding="utf-8") == "was here, then edited"


@pytest.mark.parametrize("finish", ["start", "second try"])
async def test_a_cut_undo_of_a_changed_file_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, finish: str
) -> None:
    audit_id, source, _, asset_id, now = await _edited_move(tmp_path)
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _undo(audit_id, now)
    mend()

    if finish == "start":
        assert await _settle() == 0
    else:
        await _undo(audit_id, now)

    (undone,) = await _entries("ROLLBACK")
    assert undone.sha256_after == now and undone.details["content_changed"] is True
    asset = await _asset(asset_id)
    assert (Path(asset.full_path), asset.sha256) == (source.resolve(), now)


async def test_a_pair_cut_after_both_moves_with_a_changed_file_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (move, aside), _, dest = await _pair(tmp_path, MoveConflictPolicy.RENAME_EXISTING)
    Path(aside.dest_path).write_text("was here, then edited", encoding="utf-8")
    with pytest.raises(ChangedSinceMove) as refused:
        await _undo(move.id)
    accept = refused.value.current_sha256
    mend = _stop_at_move(monkeypatch, 2, after=True)
    with pytest.raises(Stopped):
        await _undo(move.id, accept)
    mend()

    await _undo(move.id, accept)

    assert len(await _entries("ROLLBACK")) == 2
    assert dest.read_text(encoding="utf-8") == "was here, then edited"


async def test_the_screen_gets_the_hash_and_sends_it_back(tmp_path: Path) -> None:
    audit_id, source, _, _, now = await _edited_move(tmp_path)
    address = f"/api/audit/{audit_id}/rollback"

    screens = {"X-Solid-Request": "1"}  # what the Control Center sends with a change
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://127.0.0.1", headers=screens
    ) as web:
        refused = await web.post(address)
        done = await web.post(address, json={"accept_sha256": [refused.json()["current_sha256"]]})

    assert refused.status_code == 409 and "File changed" in refused.json()["detail"]
    assert done.status_code == 200 and done.json()["action_type"] == "ROLLBACK"
    assert source.read_text(encoding="utf-8") == EDITED
    assert refused.json()["current_sha256"] == now
