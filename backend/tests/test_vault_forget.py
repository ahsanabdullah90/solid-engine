# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""A sealed or purged file leaves nothing of its content behind (needs a database)."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from test_contract_quarantine import _watched, client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.db.models import (
    ActionProposal,
    Asset,
    AssetChunk,
    AssetStatus,
    DuplicateGroup,
    DuplicateMatchType,
    DuplicateMember,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_expiry import TrackedExpiry
from app.db.session import AsyncSessionLocal
from app.modules.chat.rag import _retrieve_scoped_assets, _retrieve_scoped_chunks
from app.modules.sorting import workflow
from app.modules.vault import routes as vault_routes
from app.modules.vault.personal_vault import VaultError, vault_session
from app.services import forget, job_queue
from app.services.executor import record_seal, write_down
from app.services.forget import forget_content, forget_if_archived, tidy_sealed_earlier
from app.services.passage_search import find_files
from app.services.privacy import any_must_stay, in_private_folder
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker
from app.workers.arq_worker import extract_and_embed_job, ingest_file_job

PASSPHRASE = "a test passphrase"
MARKER = "zarqaledger"  # only ever in a file's content, never in its name


@pytest.fixture(autouse=True)
def locked() -> Iterator[None]:
    vault_session.lock()
    yield
    vault_session.lock()


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    jobs: list[str] = []

    async def enqueue(job: str, *args: str, **_k: object) -> None:
        jobs.append(job)

    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    return jobs


async def _drop_sorting_tables() -> None:
    async with AsyncSessionLocal() as db:
        for table in ("writes", "blobs", "migrations", ""):
            name = f"checkpoint_{table}" if table else "checkpoints"
            await db.execute(text(f"DROP TABLE IF EXISTS {name}"))
        await db.commit()
    workflow._checkpoint_ready.clear()


async def _filled(client: httpx.AsyncClient, folder: Path) -> str:
    """A private file with everything the app can take from one."""
    await _drop_sorting_tables()  # they outlive the tables the other fixtures drop
    folder.mkdir()
    asset_id = (await _watched(client, folder, "note.txt"))["note.txt"]
    (folder / "note.txt").write_text(f"the {MARKER} passage\n", encoding="utf-8")
    await extract_and_embed_job({}, asset_id)
    await workflow.prepare_workflow_tables("api")
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None
        asset.status = AssetStatus.INBOX
        asset.summary = MARKER
        asset.tags = [MARKER]
        asset.extracted_text_preview = MARKER
        db.add(AssetChunk(asset_id=asset.id, chunk_index=9, content=MARKER))
        db.add(
            TrackedExpiry(
                asset_id=asset.id,
                title=MARKER,
                expires_on=dt.date(2030, 1, 1),
                extracted_snippet=MARKER,
            )
        )
        group = DuplicateGroup(match_type=DuplicateMatchType.EXACT, diff_summary=MARKER)
        db.add(group)
        await db.flush()
        db.add(DuplicateMember(group_id=group.id, asset_id=asset.id))
        db.add(
            ActionProposal(
                asset_id=asset.id,
                action_type=ProposalActionType.LINK,
                reason=MARKER,
                status=ProposalStatus.PROPOSED,
            )
        )
        await db.execute(
            text(
                "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint,"
                " metadata) VALUES (:run, '', '1', CAST(:state AS jsonb), '{}')"
            ),
            {"run": f"asset-{asset.id}-abc", "state": f'{{"preview": "{MARKER}"}}'},
        )
        await db.commit()
    return asset_id


async def _places_holding_the_marker() -> list[str]:
    found = []
    async with AsyncSessionLocal() as db:
        columns = await db.execute(
            text(
                "SELECT table_name, column_name, data_type FROM information_schema.columns"
                " WHERE table_schema = 'public' AND data_type IN"
                " ('text', 'character varying', 'jsonb', 'json', 'ARRAY', 'bytea')"
            )
        )
        for table, column, kind in columns.all():
            as_text = (
                f"encode({column}, 'escape')" if kind == "bytea" else f"CAST({column} AS text)"
            )
            query = f"SELECT count(*) FROM {table} WHERE {as_text} ILIKE :m"
            if await db.scalar(text(query), {"m": f"%{MARKER}%"}):
                found.append(f"{table}.{column}")
    return found


async def _found_by_search_and_chat() -> int:
    async with AsyncSessionLocal() as db:
        by_search = await find_files(db, MARKER)
        by_chat, _ = await _retrieve_scoped_assets(
            db, question=MARKER, scope_type=None, scope_id=None, top_k=5
        )
        by_passage, _ = await _retrieve_scoped_chunks(
            db, question=MARKER, scope_type=None, scope_id=None, top_k=5
        )
    return len(by_search) + len(by_chat) + len(by_passage)


async def test_sealing_removes_the_content_and_a_restore_brings_it_back(
    client: httpx.AsyncClient, tmp_path: Path, queued: list[str]
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    assert await _places_holding_the_marker()
    assert await _found_by_search_and_chat()
    await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})

    sealed = await client.post(
        "/api/vault/seal", json={"asset_id": asset_id, "passphrase_again": PASSPHRASE}
    )

    assert sealed.status_code == 200, sealed.text
    assert await _places_holding_the_marker() == []
    assert await _found_by_search_and_chat() == 0
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None and asset.filename == "note.txt"
        assert await db.scalar(select(func.count()).select_from(AssetChunk)) == 0
        expiry = await db.scalar(select(TrackedExpiry))
        assert expiry is not None and expiry.expires_on == dt.date(2030, 1, 1)
        assert (await db.scalar(select(ActionProposal.status))) == ProposalStatus.EXPIRED

    queued.clear()
    restored = await client.post(f"/api/vault/unseal/{sealed.json()['vault_item_id']}", json={})

    assert restored.status_code == 200, restored.text
    assert queued == ["ingest_file_job"]  # as a new file: the folder's level decides
    assert (await _row(asset_id)).status == AssetStatus.NEW
    await extract_and_embed_job({}, asset_id)
    assert await _found_by_search_and_chat()


async def _row(asset_id: str) -> Asset:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None
        return asset


async def _seal(client: httpx.AsyncClient, asset_id: str) -> str:
    await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})
    sealed = await client.post(
        "/api/vault/seal", json={"asset_id": asset_id, "passphrase_again": PASSPHRASE}
    )
    assert sealed.status_code == 200, sealed.text
    return str(sealed.json()["vault_item_id"])


async def test_a_restore_into_a_list_only_folder_is_not_read(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def enqueue(job: str, *args: str, **_k: object) -> None:
        assert job == "ingest_file_job"
        await ingest_file_job({}, *args)

    monkeypatch.setattr(job_queue, "enqueue", enqueue)
    asset_id = await _filled(client, tmp_path / "private")
    item = await _seal(client, asset_id)
    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, (await db.get(Asset, uuid.UUID(asset_id))).root_id)
        assert root is not None
        root.processing_level = "list"
        await db.commit()

    restored = await client.post(f"/api/vault/unseal/{item}", json={})

    assert restored.status_code == 200, restored.text
    row = await _row(asset_id)
    assert row.status == AssetStatus.INDEXED and row.extracted_text_preview is None
    assert await _places_holding_the_marker() == []


async def test_a_seal_while_the_file_is_being_read_leaves_nothing(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, queued: list[str]
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    whole_file = arq_worker._read_whole_file

    async def sealed_meanwhile(asset: Asset, **options: Any) -> Any:
        found = await whole_file(asset, **options)
        await _seal(client, asset_id)
        return found

    monkeypatch.setattr(arq_worker, "_read_whole_file", sealed_meanwhile)

    result = await extract_and_embed_job({}, asset_id)

    assert result["reason"] == "file_gone"
    assert await _places_holding_the_marker() == []
    assert (await _row(asset_id)).status == AssetStatus.ARCHIVED


async def test_a_seal_while_the_file_is_being_sorted_leaves_nothing(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, queued: list[str]
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    gate = workflow.privacy_gate_node

    async def sealed_meanwhile(state: Any) -> Any:
        answer = await gate(state)
        await _seal(client, asset_id)
        return answer

    monkeypatch.setattr(workflow, "privacy_gate_node", sealed_meanwhile)

    await workflow.run_file_workflow(asset_id)

    assert await _places_holding_the_marker() == []
    assert (await _row(asset_id)).status == AssetStatus.ARCHIVED


async def test_a_damaged_sealed_copy_keeps_the_apps_text(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None
        entry = await write_down(
            db, "VAULT_SEAL", asset.full_path, tmp_path / "sealed.bin", "a" * 64, {}
        )
        entry.details = {
            "asset_id": asset_id,
            "vault_item_id": str(uuid.uuid4()),
            "quarantined_original_path": str(tmp_path / "aside"),
            "original_filename": "note.txt",
            "original_size_bytes": 1,
            "encrypted_size_bytes": 1,
            "ciphertext_sha256": "b" * 64,
            "backend": "AES_256_GCM",
            "crypto_metadata": {},
        }
        await record_seal(db, entry, intact=False)
        await db.commit()
    await forget_if_archived(uuid.UUID(asset_id))
    async with AsyncSessionLocal() as db:
        await tidy_sealed_earlier(db)

    assert "assets.extracted_text_preview" in await _places_holding_the_marker()


async def test_files_purged_earlier_are_cleaned_at_start_and_one_failure_stops_nothing(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    async with AsyncSessionLocal() as db:
        (await db.get(Asset, uuid.UUID(asset_id))).status = AssetStatus.ARCHIVED
        await db.commit()

    async with AsyncSessionLocal() as db:
        await tidy_sealed_earlier(db)  # its file is still there: not a purged one
    assert await _places_holding_the_marker()
    (tmp_path / "private" / "note.txt").unlink()

    async def broken(*_a: object) -> None:
        raise RuntimeError("no")

    with monkeypatch.context() as failing:
        failing.setattr(forget, "forget_content", broken)
        async with AsyncSessionLocal() as db:
            await tidy_sealed_earlier(db)

    async with AsyncSessionLocal() as db:
        await tidy_sealed_earlier(db)
    assert await _places_holding_the_marker() == []


async def test_an_archived_row_is_not_found_even_with_its_text(
    client: httpx.AsyncClient, tmp_path: Path, queued: list[str]
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    async with AsyncSessionLocal() as db:
        (await db.get(Asset, uuid.UUID(asset_id))).status = AssetStatus.ARCHIVED
        await db.commit()

    assert await _found_by_search_and_chat() == 0


async def test_files_sealed_by_an_earlier_version_are_cleaned_at_start(
    client: httpx.AsyncClient, tmp_path: Path, queued: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id = await _filled(client, tmp_path / "private")
    await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})

    async def as_before(*_a: object) -> None:
        return None

    with monkeypatch.context() as earlier:
        earlier.setattr("app.services.executor.forget_content", as_before)
        sealed = await client.post(
            "/api/vault/seal", json={"asset_id": asset_id, "passphrase_again": PASSPHRASE}
        )
    assert sealed.status_code == 200, sealed.text
    assert await _places_holding_the_marker()

    async with AsyncSessionLocal() as db:
        await tidy_sealed_earlier(db)

    assert await _places_holding_the_marker() == []


async def test_a_file_that_was_not_sealed_keeps_its_content_at_start(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    await _filled(client, tmp_path / "private")
    before = await _places_holding_the_marker()
    async with AsyncSessionLocal() as db:
        await tidy_sealed_earlier(db)
    assert await _places_holding_the_marker() == before


async def test_forgetting_works_without_any_sorting_tables(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    asset_id = (await _watched(client, folder, "a.txt"))["a.txt"]
    await _drop_sorting_tables()
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None
        await forget_content(db, asset)
        await db.commit()


async def _open_sealed_file(
    client: httpx.AsyncClient, tmp_path: Path, private: bool = False
) -> tuple[str, str, Path]:
    """A file of a folder, open unless asked, sealed: (its record, the vault item, its folder)."""
    folder = tmp_path / "open"
    asset_id = await _filled(client, folder)
    async with AsyncSessionLocal() as db:
        root = await db.get(WatchedRoot, (await db.get(Asset, uuid.UUID(asset_id))).root_id)
        assert root is not None
        root.local_only = private
        await db.commit()
    return asset_id, await _seal(client, asset_id), folder


async def _at(path: Path) -> Asset:
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset).where(Asset.full_path == str(path.resolve())))
        assert asset is not None, path
        return asset


async def _held(asset: Asset) -> bool:
    async with AsyncSessionLocal() as db:
        answers = {await in_private_folder(db, asset), await any_must_stay(db, [asset.id])}
    assert len(answers) == 1
    return answers.pop()


async def _scan(root_id: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, root_id))


@pytest.mark.parametrize("private", [False, True])
async def test_a_file_opened_elsewhere_stays_here_also_after_it_is_changed(
    client: httpx.AsyncClient, tmp_path: Path, queued: list[str], private: bool
) -> None:
    asset_id, item, folder = await _open_sealed_file(client, tmp_path, private)
    if private:  # from the private folder into an open one
        folder = tmp_path / "elsewhere"
        folder.mkdir()
        async with AsyncSessionLocal() as db:
            db.add(WatchedRoot(name="elsewhere", root_path=str(folder), local_only=False))
            await db.commit()
    target = folder / "opened.txt"

    opened = await client.post(f"/api/vault/unseal/{item}", json={"target_path": str(target)})

    assert opened.status_code == 200, opened.text
    sealed, made = await _row(asset_id), await _at(target)
    assert sealed.status == AssetStatus.ARCHIVED  # the sealed record stays as it was
    assert made.id != sealed.id and made.root_id == sealed.root_id
    assert await _held(made)
    target.write_text("quite other words now, nothing like before\n", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        lies_in_root = await db.scalar(
            select(WatchedRoot).where(WatchedRoot.root_path == str(folder))
        )
    await _scan(lies_in_root.id)  # the folder it lies in lists it
    changed = await _at(target)
    assert changed.id == made.id  # the same record, whatever the file holds now
    changed.private_found = False  # as reading it again would say
    assert changed.size_bytes != sealed.size_bytes
    assert await _held(changed)
    copy = folder / "copy of opened.txt"
    copy.write_bytes(target.read_bytes())
    await _scan(lies_in_root.id)
    assert await _held(await _at(copy))


async def test_a_file_put_back_in_its_place_stays_here(
    client: httpx.AsyncClient, tmp_path: Path, queued: list[str]
) -> None:
    asset_id, item, _ = await _open_sealed_file(client, tmp_path)

    opened = await client.post(f"/api/vault/unseal/{item}", json={})

    assert opened.status_code == 200, opened.text
    async with AsyncSessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(Asset)) == 1
    assert await _held(await _row(asset_id))


async def test_what_was_written_down_holds_the_file_after_a_cut(
    client: httpx.AsyncClient, tmp_path: Path, queued: list[str]
) -> None:
    _, item, folder = await _open_sealed_file(client, tmp_path)
    target = folder / "cut.txt"
    async with AsyncSessionLocal() as db:  # written down, the file written, then the cut
        await write_down(
            db,
            "VAULT_UNSEAL",
            "made-up.sealed",
            target.resolve(),
            "0" * 64,
            {"vault_item_id": item},
        )
    target.write_text("changed since it was opened\n", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot))
    await _scan(root.id)

    assert await _held(await _at(target))


async def test_an_opening_that_failed_leaves_no_record(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(**_: object) -> None:
        raise VaultError("no")

    _, item, folder = await _open_sealed_file(client, tmp_path)
    monkeypatch.setattr(vault_routes, "unseal_path_on_disk", fails)

    opened = await client.post(
        f"/api/vault/unseal/{item}", json={"target_path": str(folder / "opened.txt")}
    )

    assert opened.status_code == 400
    async with AsyncSessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(Asset)) == 1
