# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""A sealed or purged file leaves nothing of its content behind (needs a database)."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from pathlib import Path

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
)
from app.db.models_expiry import TrackedExpiry
from app.db.session import AsyncSessionLocal
from app.modules.chat.rag import _retrieve_scoped_assets, _retrieve_scoped_chunks
from app.modules.search.hybrid import hybrid_search_assets
from app.modules.sorting import workflow
from app.modules.vault.personal_vault import vault_session
from app.services import job_queue
from app.services.forget import forget_content, tidy_sealed_earlier
from app.workers.arq_worker import extract_and_embed_job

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
        by_search = await hybrid_search_assets(db, query=MARKER, query_embedding=None)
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
    assert "extract_and_embed_job" in queued
    await extract_and_embed_job({}, asset_id)
    assert await _found_by_search_and_chat()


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
