"""One privacy check for recordings, categories and names (safety rule 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.db.models import (
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    Category,
    LinkSource,
    LinkTargetType,
    Project,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.modules.chat.rag import _category_is_private, _load_privacy_facts
from app.modules.cloud_storage.routes_cloud import _upload_block_reason
from app.services.extractors import EARLIER_STORED_CHUNKS
from app.services.ocr import OcrOutcome
from app.services.privacy import (
    any_must_stay,
    check_stored_transcripts,
    is_name_sensitive,
    is_text_sensitive,
    linked_to_private_category,
    private_targets,
)
from app.services.transcription import SOURCE_WAITING, SOURCE_WHISPER
from app.workers import arq_worker

NUMBER = "AB1234567"


async def _file(tmp_path: Path, name: str = "talk.mp3", **more: Any) -> Asset:
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot))
        if root is None:
            root = WatchedRoot(name="open", root_path=str(tmp_path), local_only=False)
            db.add(root)
            await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(tmp_path / name),
            filename=name,
            ext=Path(name).suffix,
            status=AssetStatus.INDEXED,
            **more,
        )
        db.add(asset)
        await db.commit()
        return asset


async def test_a_category_three_levels_down(tmp_path: Path) -> None:
    asset = await _file(tmp_path, "plan.txt")
    async with AsyncSessionLocal() as db:
        top = Category(name="Papers", is_sensitive=True)
        db.add(top)
        await db.flush()
        middle = Category(name="Home", parent_id=top.id)
        db.add(middle)
        await db.flush()
        low = Category(name="Garden", parent_id=middle.id)
        db.add(low)
        await db.flush()
        db.add(
            AssetLink(
                asset_id=asset.id,
                target_type=LinkTargetType.CATEGORY,
                target_id=low.id,
                source=LinkSource.USER,
                confidence=1.0,
            )
        )
        await db.commit()
        asset = await db.get(Asset, asset.id)
        assert await linked_to_private_category(db, asset.id) is True  # sorting and the rest
        assert await _category_is_private(db, low.id) is True  # a chat about the category
        assert asset.id in (await _load_privacy_facts(db, [asset]))[1]  # chat, any file
        assert await any_must_stay(db, [asset.id]) is True  # the door
        assert await _upload_block_reason(db, asset) is not None


def test_a_number_alone_counts_in_a_name_or_a_question() -> None:
    for words in (NUMBER, f"when does {NUMBER} expire", "ab 1234567"):
        assert is_text_sensitive(words) is False  # in a file's text a word beside it is needed
        assert is_name_sensitive(words) is True
    assert is_name_sensitive("invoice 1234567") is False


async def test_a_number_in_a_project_or_category_name() -> None:
    async with AsyncSessionLocal() as db:
        named = Project(name=f"Visa {NUMBER}", slug="visa")
        keyed = Project(name="Travel", slug="travel", keywords=[NUMBER])
        plain = Project(name="Garden", slug="garden")
        category = Category(name=NUMBER)
        db.add_all([named, keyed, plain, category])
        await db.commit()
        private = await private_targets(db)
        assert {named.id, keyed.id, category.id} <= private
        assert plain.id not in private


async def test_the_whole_transcript_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The private word lies far past what is kept of the text."""
    (tmp_path / "talk.mp3").write_bytes(b"sound")
    asset = await _file(tmp_path)
    words = "a quiet day in the garden. " * 40_000 + "my passport number"

    async def heard(_path: str) -> OcrOutcome:
        return OcrOutcome(words, SOURCE_WHISPER)

    async def nothing_blocks(_ctx: dict) -> None:
        return None

    monkeypatch.setattr(arq_worker, "transcriber_ready", lambda: True)
    monkeypatch.setattr(arq_worker, "_heavy_blocked", nothing_blocks)
    monkeypatch.setattr(arq_worker, "transcribe", heard)
    await arq_worker.extract_and_embed_job({}, str(asset.id))  # the real first reading
    async with AsyncSessionLocal() as db:
        waiting = await db.get(Asset, asset.id)
        assert waiting.text_source == SOURCE_WAITING
    assert (await arq_worker.transcribe_waiting_files_job({}))["transcribed"] == 1
    async with AsyncSessionLocal() as db:
        assert (await db.get(Asset, asset.id)).private_found is True


async def test_transcripts_already_stored_are_checked_once(tmp_path: Path) -> None:
    """As the first reading left them: marked as not private."""
    kept = {"text_source": SOURCE_WHISPER, "private_found": False}
    private = await _file(tmp_path, "a.mp3", **kept)
    plain = await _file(tmp_path, "b.mp3", **kept)
    cut = await _file(tmp_path, "c.mp3", **kept)
    async with AsyncSessionLocal() as db:
        db.add(AssetChunk(asset_id=private.id, chunk_index=0, content="my passport number"))
        db.add(AssetChunk(asset_id=plain.id, chunk_index=0, content="a quiet day"))
        db.add_all(
            AssetChunk(asset_id=cut.id, chunk_index=n, content="a quiet day")
            for n in range(EARLIER_STORED_CHUNKS)
        )
        await db.commit()
        assert await check_stored_transcripts(db) == 3
        assert await check_stored_transcripts(db) == 0  # the mark holds the version
        rows = await db.scalars(select(Asset).execution_options(populate_existing=True))
        found = {a.filename: a.private_found for a in rows}
    assert found == {"a.mp3": True, "b.mp3": False, "c.mp3": True}
