"""A file moved again outside the app: undo offers to take it back from where it is now."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import SET_ASIDE, _asset, _entries, _moved, _pair

from app.db.models import Asset, AuditLog
from app.db.session import AsyncSessionLocal
from app.main import app
from app.modules.sorting.nodes import _move_was_undone
from app.services.executor import (
    MoveConflictPolicy,
    MovedOutside,
    SafeExecutionError,
    SafeExecutor,
)
from app.services.hashing import compute_sha256


async def _undo(audit_id: uuid.UUID, accept_path: str | None = None) -> AuditLog:
    async with AsyncSessionLocal() as db:
        return await SafeExecutor.rollback_audit_log(db, audit_id, accept_path=accept_path)


async def _move_outside(asset_id: uuid.UUID, new: Path, *, seen: bool = True) -> None:
    """Another program moved the file; `seen` leaves what the folder scan writes down."""
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        assert asset is not None
        old = Path(asset.full_path)
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
        asset.full_path = str(new)
        if seen:
            db.add(
                AuditLog(
                    action_type="EXTERNAL_MOVE_DETECTED",
                    source_path=str(old),
                    dest_path=str(new),
                    details={"asset_id": str(asset_id)},
                    reversible=False,
                )
            )
        await db.commit()


async def test_it_is_refused_with_the_place_then_moved_back_from_there(tmp_path: Path) -> None:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    held = compute_sha256(dest)
    first, second = tmp_path.resolve() / "one" / "a.txt", tmp_path.resolve() / "two" / "b.txt"
    await _move_outside(asset_id, first)
    await _move_outside(asset_id, second)

    with pytest.raises(MovedOutside) as refused:
        await _undo(audit_id)
    assert refused.value.current_path == str(second)
    with pytest.raises(MovedOutside):
        await _undo(audit_id, str(first))  # not where it is: nothing moves
    assert second.exists() and await _entries("ROLLBACK") == []

    undone = await _undo(audit_id, str(second))

    assert compute_sha256(source) == held and not second.exists()
    assert (undone.source_path, undone.dest_path) == (str(second), str(source.resolve()))
    assert Path((await _asset(asset_id)).full_path) == source.resolve()


async def test_a_place_the_scan_cannot_account_for_is_not_offered(tmp_path: Path) -> None:
    audit_id, source, _, asset_id = await _moved(tmp_path)
    elsewhere = tmp_path.resolve() / "elsewhere.txt"
    await _move_outside(asset_id, elsewhere, seen=False)

    with pytest.raises(SafeExecutionError, match="no longer at") as refused:
        await _undo(audit_id, str(elsewhere))

    assert not isinstance(refused.value, MovedOutside)
    assert elsewhere.exists() and not source.exists()


async def test_the_screen_gets_the_place_and_sends_it_back(tmp_path: Path) -> None:
    audit_id, source, _, asset_id = await _moved(tmp_path)
    elsewhere = tmp_path.resolve() / "elsewhere.txt"
    await _move_outside(asset_id, elsewhere)
    address = f"/api/audit/{audit_id}/rollback"

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    ) as web:
        refused = await web.post(address)
        done = await web.post(address, json={"accept_path": refused.json()["current_path"]})

    assert refused.status_code == 409 and "outside the app" in refused.json()["detail"]
    assert "current_sha256" not in refused.json()
    assert done.status_code == 200 and source.exists() and not elsewhere.exists()


async def test_a_move_taken_back_is_not_offered_again_for_that_folder(tmp_path: Path) -> None:
    audit_id, _, dest, asset_id = await _moved(tmp_path)
    asset = await _asset(asset_id)
    async with AsyncSessionLocal() as db:
        assert not await _move_was_undone(db, asset, dest.parent)
    await _undo(audit_id)

    async with AsyncSessionLocal() as db:
        assert await _move_was_undone(db, asset, dest.parent)
        assert not await _move_was_undone(db, asset, tmp_path / "another folder")


async def test_a_taken_old_name_is_never_overwritten(tmp_path: Path) -> None:
    audit_id, source, _, asset_id = await _moved(tmp_path)
    elsewhere = tmp_path.resolve() / "elsewhere.txt"
    await _move_outside(asset_id, elsewhere)
    source.write_text("a newcomer", encoding="utf-8")

    with pytest.raises(SafeExecutionError, match="another file is now at"):
        await _undo(audit_id, str(elsewhere))

    assert source.read_text(encoding="utf-8") == "a newcomer" and elsewhere.exists()


@pytest.mark.parametrize("asked", [0, 1], ids=["the move", "the file set aside"])
@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_neither_half_of_a_pair_follows_a_file_moved_outside(
    tmp_path: Path, policy: MoveConflictPolicy, asked: int
) -> None:
    logs, _, dest = await _pair(tmp_path, policy)
    moved = uuid.UUID(logs[0].details["asset_id"])
    elsewhere = tmp_path.resolve() / "elsewhere.txt"
    await _move_outside(moved, elsewhere)

    with pytest.raises(SafeExecutionError) as refused:
        await _undo(logs[asked].id, str(elsewhere))

    assert not isinstance(refused.value, MovedOutside)
    assert elsewhere.exists() and not dest.exists()
    assert await _entries("ROLLBACK") == []
