"""The vault and the cloud offload write a move down before the file moves.

Each "stop" ends the request at a file move, as closing the app or losing power would.
`settle_pending_moves` is what the next start runs.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import Stopped

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.models_vault import VaultBackend, VaultItem, VaultItemStatus
from app.db.session import AsyncSessionLocal
from app.modules.cloud_storage import cloud_reconciliation, routes_cloud
from app.modules.vault import personal_vault, routes
from app.services import executor, relocate
from app.services.executor import SafeExecutor, settle_pending_moves
from app.services.root_marker import write_marker
from app.watcher.reconciler import mark_missing

PHRASE = "a long test passphrase"
TEXT = "A letter that must not be lost."


def _stop_at(
    monkeypatch: pytest.MonkeyPatch, module: Any, *, after: bool, number: int = 1
) -> Callable[[], None]:
    """Stop at the module's `number`th file move, before or after it. Returns how to start again."""
    real = module._verified_move
    calls = 0

    def move(src: Path, dest: Path, known: str | None = None) -> tuple[str, str]:
        nonlocal calls
        calls += 1
        if calls < number:
            return real(src, dest, known)
        if after:
            real(src, dest, known)
        raise Stopped

    monkeypatch.setattr(module, "_verified_move", move)
    return lambda: monkeypatch.setattr(module, "_verified_move", real)


@pytest.fixture(autouse=True)
def _unlocked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def proven(*_: Any) -> None:
        return None

    monkeypatch.setattr(routes.vault_session, "get_passphrase", lambda: PHRASE)
    monkeypatch.setattr(routes, "_check_before_sealing", proven)


async def _file(tmp_path: Path) -> tuple[uuid.UUID, Path]:
    path = tmp_path / "watched" / "letter.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_text(TEXT, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(path.parent.resolve()))
        db.add(root)
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(path.resolve()),
            filename=path.name,
            ext=".txt",
            status=AssetStatus.INDEXED,
        )
        db.add(asset)
        await db.commit()
        return asset.id, path.resolve()


async def _seal(asset_id: uuid.UUID) -> dict:
    async with AsyncSessionLocal() as db:
        body = routes.SealAssetRequest(asset_id=asset_id, backend=VaultBackend.AES_256_GCM)
        return await routes.seal_asset(body, db)


async def _settle() -> int:
    async with AsyncSessionLocal() as db:
        return await settle_pending_moves(db)


async def _asset(asset_id: uuid.UUID) -> Asset:
    async with AsyncSessionLocal() as db:
        return await db.get(Asset, asset_id)


async def _entries() -> list[AuditLog]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(AuditLog).order_by(AuditLog.created_at))).all())


async def _items() -> list[VaultItem]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(VaultItem))).all())


async def test_the_entry_is_committed_before_the_original_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    _stop_at(monkeypatch, personal_vault, after=False)

    with pytest.raises(Stopped):
        await _seal(asset_id)

    (entry,) = await _entries()  # another session sees it: it was committed
    assert entry.action_type == "VAULT_SEAL_PENDING" and entry.source_path == str(path)
    assert Path(entry.dest_path).is_file()  # the sealed copy, already checked
    assert path.read_text(encoding="utf-8") == TEXT


async def test_a_cut_before_the_move_leaves_the_original_and_names_the_sealed_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    start_again = _stop_at(monkeypatch, personal_vault, after=False)
    with pytest.raises(Stopped):
        await _seal(asset_id)
    start_again()

    assert await _settle() == 0

    (entry,) = await _entries()
    assert entry.action_type == "VAULT_SEAL_NOT_DONE"
    assert Path(entry.dest_path).suffix == ".sldvlt" and Path(entry.dest_path).is_file()
    assert path.read_text(encoding="utf-8") == TEXT
    assert await _items() == [] and (await _asset(asset_id)).status == AssetStatus.INDEXED


async def test_a_cut_after_the_move_is_recorded_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    start_again = _stop_at(monkeypatch, personal_vault, after=True)
    with pytest.raises(Stopped):
        await _seal(asset_id)
    start_again()
    assert await _items() == []

    assert await _settle() == 0

    (entry,) = await _entries()
    (item,) = await _items()
    assert (entry.action_type, entry.reversible) == ("VAULT_SEAL", False)
    assert (item.asset_id, item.original_path, item.vault_path) == (
        asset_id,
        str(path),
        entry.dest_path,
    )
    assert Path(item.quarantined_original_path).read_text(encoding="utf-8") == TEXT
    assert entry.sha256_after == item.ciphertext_sha256
    assert (await _asset(asset_id)).status == AssetStatus.ARCHIVED


async def test_a_sealing_records_the_same_without_a_cut(tmp_path: Path) -> None:
    asset_id, path = await _file(tmp_path)

    answer = await _seal(asset_id)

    (entry,) = await _entries()
    (item,) = await _items()
    assert answer["vault_item_id"] == str(item.id)
    assert (entry.action_type, entry.sha256_after) == ("VAULT_SEAL", item.ciphertext_sha256)
    assert not path.exists() and (await _asset(asset_id)).status == AssetStatus.ARCHIVED


async def test_a_file_changed_while_being_sealed_stays_where_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    real = routes.restate

    async def edited_meanwhile(*args: Any) -> None:
        await real(*args)  # the move is written down
        path.write_text("edited", encoding="utf-8")

    monkeypatch.setattr(routes, "restate", edited_meanwhile)

    with pytest.raises(routes.HTTPException) as refused:
        await _seal(asset_id)

    assert "changed" in refused.value.detail
    assert path.read_text(encoding="utf-8") == "edited"
    (entry,) = await _entries()
    assert entry.action_type == "VAULT_SEAL_NOT_DONE" and await _items() == []


async def test_a_second_click_does_not_seal_the_file_twice(tmp_path: Path) -> None:
    asset_id, path = await _file(tmp_path)

    first, second = await asyncio.gather(_seal(asset_id), _seal(asset_id), return_exceptions=True)

    assert isinstance(first, dict)
    assert isinstance(second, routes.HTTPException) and "already sealed" in second.detail
    assert [e.action_type for e in await _entries()] == ["VAULT_SEAL"]
    assert len(list((path.parent / ".solid_vault").glob("*.sldvlt"))) == 1


async def test_the_sealed_copy_is_on_disk_before_the_move_is_written_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _ = await _file(tmp_path)
    order: list[str] = []
    real_flush, real_write = personal_vault.flush_to_disk, routes.restate

    def flush(path: Path) -> None:
        order.append(f"flushed {path.suffix}")
        real_flush(path)

    async def write(*args: Any) -> None:
        order.append("written down")  # the move, after the sealed copy's own entry
        await real_write(*args)

    monkeypatch.setattr(personal_vault, "flush_to_disk", flush)
    monkeypatch.setattr(routes, "restate", write)

    await _seal(asset_id)

    assert order == ["flushed .sldvlt", "written down"]


@pytest.mark.parametrize("damage", ["changed", "gone"])
async def test_a_sealed_copy_damaged_in_a_cut_is_not_called_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    asset_id, _ = await _file(tmp_path)
    start_again = _stop_at(monkeypatch, personal_vault, after=True)
    with pytest.raises(Stopped):
        await _seal(asset_id)
    start_again()
    (entry,) = await _entries()
    if damage == "changed":
        Path(entry.dest_path).write_bytes(b"half a file")
    else:
        Path(entry.dest_path).unlink()

    assert await _settle() == 0

    (item,) = await _items()
    assert (item.status, item.last_verified_at) == (VaultItemStatus.ERROR, None)
    assert Path(item.quarantined_original_path).read_text(encoding="utf-8") == TEXT
    assert (await _entries())[0].details["sealed_copy"] == "damaged or missing"


async def test_a_scan_that_missed_the_file_meanwhile_leaves_no_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _ = await _file(tmp_path)
    start_again = _stop_at(monkeypatch, personal_vault, after=True)
    with pytest.raises(Stopped):
        await _seal(asset_id)
    start_again()
    async with AsyncSessionLocal() as db:
        mark_missing(await db.get(Asset, asset_id), datetime.now(UTC))
        await db.commit()

    assert await _settle() == 0

    asset = await _asset(asset_id)
    assert (asset.status, asset.status_before_missing, asset.missing_since) == (
        AssetStatus.ARCHIVED,
        None,
        None,
    )


async def test_a_restore_that_stops_halfway_names_both_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    sealed = await _seal(asset_id)
    real = personal_vault._verified_move
    calls = 0

    def second_fails(src: Path, dest: Path, known: str | None = None) -> tuple[str, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise executor.SafeExecutionError("it is open in another program")
        return real(src, dest, known)

    monkeypatch.setattr(personal_vault, "_verified_move", second_fails)

    with pytest.raises(routes.HTTPException) as refused:
        await _restore_over(sealed["vault_item_id"], path)

    (entry,) = [e for e in await _entries() if e.action_type.startswith("VAULT_REPLACE")]
    assert entry.action_type == "VAULT_REPLACE"
    (restored,) = path.parent.glob("letter_restored_*")
    assert str(entry.dest_path) in refused.value.detail
    assert str(restored) in refused.value.detail

    assert entry.reversible and not path.exists()
    async with AsyncSessionLocal() as db:
        await executor.SafeExecutor.rollback_audit_log(db, entry.id)
    assert path.read_text(encoding="utf-8") == "the file in the way"
    assert restored.read_text(encoding="utf-8") == TEXT


@pytest.mark.parametrize("cut", [False, True])
async def test_a_file_a_restore_replaced_comes_back_with_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    asset_id, path = await _file(tmp_path)
    sealed = await _seal(asset_id)
    if cut:  # after both moves and before the record
        start_again = _stop_at(monkeypatch, personal_vault, after=True, number=2)
        with pytest.raises(Stopped):
            await _restore_over(sealed["vault_item_id"], path)
        start_again()
        assert await _settle() == 0
    else:
        await _restore_over(sealed["vault_item_id"], path)
    assert path.read_text(encoding="utf-8") == TEXT
    (entry,) = [e for e in await _entries() if e.action_type == "VAULT_REPLACE"]
    assert entry.reversible

    async with AsyncSessionLocal() as db:
        await executor.SafeExecutor.rollback_audit_log(db, entry.id)

    assert path.read_text(encoding="utf-8") == "the file in the way"
    (beside,) = path.parent.glob("letter_restored_*")
    assert beside.read_text(encoding="utf-8") == TEXT
    undone = [e for e in await _entries() if e.reverted_at]
    assert sorted(e.action_type for e in undone) == ["VAULT_REPLACE", "VAULT_RESTORE_PLACE"]


async def test_a_replaced_file_comes_back_with_undo_after_the_folder_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relocate, "backup_postgres_db", lambda *a, **k: {"status": "ok"})
    asset_id, path = await _file(tmp_path)
    sealed = await _seal(asset_id)
    await _restore_over(sealed["vault_item_id"], path)
    (entry,) = [e for e in await _entries() if e.action_type == "VAULT_REPLACE"]
    async with AsyncSessionLocal() as db:
        root_id = (await db.get(Asset, asset_id)).root_id
    write_marker(path.parent, str(root_id))
    moved = tmp_path / "moved"
    shutil.move(path.parent, moved)
    async with AsyncSessionLocal() as db:
        await relocate.relocate_root(db, await db.get(WatchedRoot, root_id), moved)

    async with AsyncSessionLocal() as db:
        await executor.SafeExecutor.rollback_audit_log(db, entry.id)

    assert (moved / path.name).read_text(encoding="utf-8") == "the file in the way"
    (beside,) = moved.glob("letter_restored_*")
    assert beside.read_text(encoding="utf-8") == TEXT
    assert not path.parent.exists()


@pytest.mark.usefixtures("_cloud_copy_unchanged")
async def test_an_offload_settled_after_a_scan_missed_the_file_leaves_no_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_id, asset_id, _ = await _offloadable(tmp_path)
    start_again = _stop_at(monkeypatch, cloud_reconciliation, after=True)
    with pytest.raises(Stopped):
        await _offload(record_id)
    start_again()
    async with AsyncSessionLocal() as db:
        mark_missing(await db.get(Asset, asset_id), datetime.now(UTC))
        await db.commit()

    assert await _settle() == 0

    asset = await _asset(asset_id)
    assert (asset.status, asset.status_before_missing, asset.missing_since) == (
        AssetStatus.QUARANTINED,
        None,
        None,
    )


async def _restore_over(item_id: str, path: Path) -> dict:
    path.write_text("the file in the way", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        return await routes.unseal_vault_item(
            uuid.UUID(item_id), routes.UnsealRequest(overwrite=True), db
        )


@pytest.mark.parametrize("cut", [None, "before", "after"])
async def test_a_file_replaced_by_a_restore_is_written_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str | None
) -> None:
    asset_id, path = await _file(tmp_path)
    sealed = await _seal(asset_id)
    if cut:
        start_again = _stop_at(monkeypatch, personal_vault, after=cut == "after")
        with pytest.raises(Stopped):
            await _restore_over(sealed["vault_item_id"], path)
        start_again()
        assert await _settle() == 0
    else:
        await _restore_over(sealed["vault_item_id"], path)

    (entry,) = [e for e in await _entries() if e.action_type.startswith("VAULT_REPLACE")]
    if cut == "before":
        assert entry.action_type == "VAULT_REPLACE_NOT_DONE"
        assert path.read_text(encoding="utf-8") == "the file in the way"
    else:
        assert entry.action_type == "VAULT_REPLACE" and entry.source_path == str(path)
        assert Path(entry.dest_path).read_text(encoding="utf-8") == "the file in the way"


async def test_a_replaced_file_with_the_same_content_is_still_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, path = await _file(tmp_path)
    sealed = await _seal(asset_id)
    path.write_text(TEXT, encoding="utf-8")  # the very same bytes are back in the way
    start_again = _stop_at(monkeypatch, personal_vault, after=True, number=2)
    async with AsyncSessionLocal() as db:
        with pytest.raises(Stopped):
            await routes.unseal_vault_item(
                uuid.UUID(sealed["vault_item_id"]), routes.UnsealRequest(overwrite=True), db
            )
    start_again()

    assert await _settle() == 0

    assert "VAULT_REPLACE" in [e.action_type for e in await _entries()]


async def _offloadable(tmp_path: Path) -> tuple[uuid.UUID, uuid.UUID, Path]:
    asset_id, path = await _file(tmp_path)
    md5, sha = cloud_reconciliation.compute_local_hashes(path)
    async with AsyncSessionLocal() as db:
        record = CloudReconciliationRecord(
            remote_name="drive",
            asset_id=asset_id,
            state=CloudSyncState.SYNCED_VERIFIED,
            local_path=str(path),
            remote_path=path.name,
            filename=path.name,
            local_md5=md5,
            local_sha256=sha,
            remote_md5=md5,
            remote_sha256=sha,
            safe_to_offload=True,
        )
        db.add(record)
        await db.commit()
        return record.id, asset_id, path


async def _offload(record_id: uuid.UUID) -> dict:
    async with AsyncSessionLocal() as db:
        return await routes_cloud.safe_offload_local_copy(record_id, db)


@pytest.fixture
def _cloud_copy_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes_cloud, "cloud_copy_problem", lambda *_: None)


@pytest.mark.usefixtures("_cloud_copy_unchanged")
@pytest.mark.parametrize("after", [False, True])
async def test_an_offload_cut_at_the_move_is_settled_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    record_id, asset_id, path = await _offloadable(tmp_path)
    start_again = _stop_at(monkeypatch, cloud_reconciliation, after=after)
    with pytest.raises(Stopped):
        await _offload(record_id)
    start_again()
    (entry,) = await _entries()
    assert entry.action_type == "CLOUD_SAFE_OFFLOAD_PENDING"

    assert await _settle() == 0

    (entry,) = await _entries()
    asset = await _asset(asset_id)
    async with AsyncSessionLocal() as db:
        record = await db.get(CloudReconciliationRecord, record_id)
    if not after:
        assert entry.action_type == "CLOUD_SAFE_OFFLOAD_NOT_DONE"
        assert path.read_text(encoding="utf-8") == TEXT
        assert asset.status == AssetStatus.INDEXED
        assert record.state == CloudSyncState.SYNCED_VERIFIED
        return
    assert (entry.action_type, entry.reversible) == ("CLOUD_SAFE_OFFLOAD", True)
    assert (asset.full_path, asset.status) == (entry.dest_path, AssetStatus.QUARANTINED)
    assert record.state == CloudSyncState.LOCAL_OFFLOADED
    assert record.offloaded_quarantine_path == entry.dest_path
    async with AsyncSessionLocal() as db:  # and it can be undone like any offload
        await SafeExecutor.rollback_audit_log(db, entry.id)
    assert path.read_text(encoding="utf-8") == TEXT
    assert (await _asset(asset_id)).status == AssetStatus.INDEXED


@pytest.mark.usefixtures("_cloud_copy_unchanged")
async def test_an_offload_that_cannot_move_closes_its_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_id, asset_id, path = await _offloadable(tmp_path)

    def locked(*_: Any) -> None:
        raise executor.SafeExecutionError("it is open in another program")

    monkeypatch.setattr(cloud_reconciliation, "_verified_move", locked)

    with pytest.raises(routes_cloud.HTTPException):
        await _offload(record_id)

    (entry,) = await _entries()
    assert entry.action_type == "CLOUD_SAFE_OFFLOAD_NOT_DONE"
    assert path.exists() and (await _asset(asset_id)).status == AssetStatus.INDEXED
