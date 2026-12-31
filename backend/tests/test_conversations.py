"""Kept project chats: follow-up questions, and what keeps a chat on this computer."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import settings
from app.db.models import (
    Asset,
    AssetChunk,
    AssetLink,
    Category,
    LinkTargetType,
    Project,
    WatchedRoot,
)
from app.db.models_system import Conversation, ConversationTurn
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.modules.chat import cache, rag, routes
from app.services import cloud_door, forget
from app.services.read_result import READER_VERSION

pytestmark = pytest.mark.skipif(os.environ.get("RUN_DB_TESTS") != "1", reason="needs a database")

SECRET = "the hidden word is marzipan"


class Sent:
    files: list[list[str]] = []  # noqa: RUF012 - the names each call gave the cloud door


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await create_tables_dev()
    yield
    await engine.dispose()  # each test has its own event loop


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A cloud AI that fails the test if it is ever given the private words."""
    sent: list[str] = []
    named = Sent.files = []

    async def send(
        provider: str, *, answer: Any, purpose: str, files: list, about: list, request: dict
    ) -> Any:
        said = str(request)
        named.append(sorted(files))
        assert not answer.private, "a private chat reached the cloud door"
        assert "marzipan" not in said.lower(), "private words were sent to the cloud"
        sent.append(said)
        text = SimpleNamespace(type="text", text="From the cloud [1].")
        return SimpleNamespace(content=[text], stop_reason="end_turn")

    async def no(*_a: object, **_k: object) -> None:
        return None

    async def not_ready(_model: str) -> bool:
        return False

    async def yes(_db: object) -> bool:
        return True

    monkeypatch.setattr(cloud_door, "send", send)
    monkeypatch.setattr(cache, "get_cached", no)
    monkeypatch.setattr(cache, "put_cached", no)
    monkeypatch.setattr(rag, "local_ai_ready", not_ready)
    monkeypatch.setattr(rag, "can_spend_cloud", yes)
    monkeypatch.setattr(settings, "anthropic_api_key", "made-up")
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    return sent


async def _file(
    word: str, content: str, *, local_only: bool = False, passage: int = 0
) -> tuple[uuid.UUID, uuid.UUID]:
    """A file with one passage in its own folder; returns (file, folder)."""
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name=word, root_path=f"/chats/{uuid.uuid4()}", local_only=local_only)
        db.add(root)
        await db.flush()
        name = f"{word}.txt"
        asset = Asset(
            root_id=root.id,
            full_path=f"{root.root_path}/{name}",
            filename=name,
            extracted_text_preview=content,
            # Read in full and nothing private found: otherwise its text stays here anyway.
            sha256="a" * 64,
            read_sha256="a" * 64,
            reader_version=READER_VERSION,
            read_complete=True,
            read_text_complete=True,
            private_found=False,
        )
        db.add(asset)
        await db.flush()
        db.add(AssetChunk(asset_id=asset.id, chunk_index=passage, content=content))
        await db.commit()
        return asset.id, root.id


async def _chat(**scope: Any) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        body = routes.ConversationStart(**scope)
        return (await routes.start_conversation(body, db))["id"]


async def _ask(chat: uuid.UUID, question: str) -> dict:
    async with AsyncSessionLocal() as db:
        body = routes.AskRequest(question=question, conversation_id=chat)
        return await routes.ask_projects(body, db)


async def _read(chat: uuid.UUID) -> dict:
    async with AsyncSessionLocal() as db:
        return await routes.read_conversation(chat, db)


def _word() -> str:
    """A word no other test's file holds (letters only: digits look like numbers)."""
    return "q" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:10])


async def test_a_follow_up_is_searched_with_the_question_before(cloud: list[str]) -> None:
    word = _word()
    asset_id, _root = await _file(word, f"{word} opens in March.")
    async with AsyncSessionLocal() as db:
        project = Project(name=word, slug=word)
        db.add(project)
        await db.flush()
        db.add(
            AssetLink(asset_id=asset_id, target_type=LinkTargetType.PROJECT, target_id=project.id)
        )
        await db.commit()
    chat = await _chat(scope_type="PROJECT", scope_id=project.id)

    await _ask(chat, f"When is {word}?")
    second = await _ask(chat, "Zzyzx qwv?")  # no word of its own that any file holds

    assert [c["filename"] for c in second["citations"]] == [f"{word}.txt"]
    assert "Earlier in this chat" in cloud[1] and f"When is {word}?" in cloud[1]
    kept = await _read(chat)
    assert kept["title"] == f"When is {word}?" and not kept["private"]
    assert [t["question"] for t in kept["turns"]][1] == "Zzyzx qwv?"
    assert kept["turns"][0]["answer"] == "From the cloud [1]."


async def test_a_private_first_turn_keeps_the_whole_chat_here(cloud: list[str]) -> None:
    hidden, open_word = _word(), _word()
    await _file(hidden, f"{hidden}: {SECRET}.", local_only=True)
    await _file(open_word, f"{open_word} is public news.")
    chat = await _chat()

    await _ask(chat, f"What does {hidden} say?")
    later = await _ask(chat, f"Tell me about {open_word}.")

    assert cloud == [] and later["is_private_local"]
    assert (await _read(chat))["private"]


async def test_a_private_later_turn_keeps_the_rest_here(cloud: list[str]) -> None:
    hidden, open_word = _word(), _word()
    await _file(open_word, f"{open_word} is public news.")
    await _file(hidden, f"{hidden}: {SECRET}.", local_only=True)
    chat = await _chat()

    await _ask(chat, f"Tell me about {open_word}.")
    assert len(cloud) == 1
    await _ask(chat, f"What does {hidden} say?")
    await _ask(chat, f"Tell me about {open_word} once more.")

    assert len(cloud) == 1
    assert (await _read(chat))["private"]


@pytest.mark.parametrize("change", ["folder", "category", "file gone"])
async def test_a_later_privacy_change_counts_for_old_turns(cloud: list[str], change: str) -> None:
    word, other = _word(), _word()
    asset_id, root_id = await _file(word, f"{word} is public news.")
    await _file(other, f"{other} is public too.")
    chat = await _chat()
    await _ask(chat, f"Tell me about {word}.")
    assert len(cloud) == 1

    async with AsyncSessionLocal() as db:
        if change == "folder":
            (await db.get(WatchedRoot, root_id)).local_only = True
        elif change == "category":
            category = Category(name=f"secret-{uuid.uuid4()}", is_sensitive=True)
            db.add(category)
            await db.flush()
            db.add(
                AssetLink(
                    asset_id=asset_id, target_type=LinkTargetType.CATEGORY, target_id=category.id
                )
            )
        else:
            await db.delete(await db.get(Asset, asset_id))
        await db.commit()
    await _ask(chat, f"Tell me about {other}.")

    assert len(cloud) == 1
    assert (await _read(chat))["private"]


async def test_a_sealed_file_leaves_no_words_in_kept_chats(cloud: list[str]) -> None:
    first, sealed = _word(), _word()
    await _file(first, f"{first} is public news.")
    asset_id, _root = await _file(sealed, f"{sealed} is public for now.")
    chat = await _chat()
    await _ask(chat, f"Tell me about {first}.")
    await _ask(chat, f"Tell me about {sealed}.")

    async with AsyncSessionLocal() as db:
        await forget.forget_content(db, await db.get(Asset, asset_id))
        await db.commit()

    turns = (await _read(chat))["turns"]
    assert not turns[0]["forgotten"] and turns[0]["citations"]
    assert turns[1]["forgotten"] and turns[1]["answer"] == "" and turns[1]["citations"] == []
    assert turns[1]["question"] == f"Tell me about {sealed}."


async def test_a_name_the_owner_gives_stays(cloud: list[str]) -> None:
    word = _word()
    await _file(word, f"{word} is public news.")
    chat = await _chat()
    async with AsyncSessionLocal() as db:
        body = routes.ConversationRename(title="  My chat ")
        assert (await routes.rename_conversation(chat, body, db))["title"] == "My chat"
    await _ask(chat, f"Tell me about {word}.")

    assert (await _read(chat))["title"] == "My chat"


async def test_a_deleted_chat_is_gone_with_its_turns(cloud: list[str]) -> None:
    word = _word()
    await _file(word, f"{word} is public news.")
    chat = await _chat()
    await _ask(chat, f"Tell me about {word}.")

    async with AsyncSessionLocal() as db:
        assert (await routes.delete_conversation(chat, db)).removed
    async with AsyncSessionLocal() as db:
        assert await db.get(Conversation, chat) is None
        left = select(func.count()).where(ConversationTurn.conversation_id == chat)
        assert await db.scalar(left.select_from(ConversationTurn)) == 0
    with pytest.raises(HTTPException) as gone:
        await _ask(chat, "Is anyone there?")
    assert gone.value.status_code == 404


async def test_a_scope_is_given_whole_or_not_at_all() -> None:
    with pytest.raises(HTTPException) as half:
        await _chat(scope_type="PROJECT")
    assert half.value.status_code == 422


async def test_earlier_source_numbers_are_taken_out_of_the_history(cloud: list[str]) -> None:
    word = _word()
    await _file(word, f"{word} is public news from the cloud.")
    chat = await _chat()
    await _ask(chat, f"Tell me about {word}.")
    await _ask(chat, f"More about {word}?")

    history = cloud[1].split("Earlier in this chat")[1].split("Excerpts:")[0]
    assert "From the cloud" in history and "[1]" not in history
    assert "every fact you state must come from the excerpts" in history


async def test_the_record_names_the_files_the_history_draws_on(cloud: list[str]) -> None:
    first, second = _word(), _word()
    await _file(first, f"{first} is public news.")
    await _file(second, f"{second} is public too.")
    chat = await _chat()
    await _ask(chat, f"Tell me about {first}.")
    await _ask(chat, f"Now about {second}.")

    assert f"{first}.txt" in Sent.files[1] and f"{second}.txt" in Sent.files[1]


async def test_a_file_waiting_to_be_read_again_keeps_only_that_turn_here(cloud: list[str]) -> None:
    word = _word()
    asset_id, _root = await _file(word, f"{word} is public news.")
    chat = await _chat()

    async def reader(version: str | None) -> None:
        async with AsyncSessionLocal() as db:
            (await db.get(Asset, asset_id)).reader_version = version
            await db.commit()

    await reader("older")
    await _ask(chat, f"Tell me about {word}.")
    await _ask(chat, f"More about {word}?")
    assert cloud == [] and not (await _read(chat))["private"]
    await reader(READER_VERSION)
    await _ask(chat, f"And {word} again?")

    assert len(cloud) == 1 and not (await _read(chat))["private"]


async def test_a_turn_remembers_its_files_also_when_nothing_was_found(
    cloud: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    word = _word()
    asset_id, _root = await _file(word, f"{word} is public news.")
    chat = await _chat()

    async def silent(provider: str, **_k: Any) -> Any:
        text = SimpleNamespace(type="text", text="Not found in your files.")
        return SimpleNamespace(content=[text], stop_reason="end_turn")

    monkeypatch.setattr(cloud_door, "send", silent)
    answer = await _ask(chat, f"Tell me about {word}.")
    assert answer["citations"] == []

    async with AsyncSessionLocal() as db:
        turn = await db.scalar(
            select(ConversationTurn).where(ConversationTurn.conversation_id == chat)
        )
        assert str(asset_id) in turn.asset_ids


async def test_a_passage_from_far_into_a_file_marks_the_chat(cloud: list[str]) -> None:
    word, other = _word(), _word()
    await _file(word, f"{word} is written on a late page.", passage=rag.CLOUD_PASSAGES)
    await _file(other, f"{other} is public news.")
    chat = await _chat()

    await _ask(chat, f"Tell me about {word}.")
    await _ask(chat, f"Tell me about {other}.")

    assert cloud == []
    assert (await _read(chat))["private"]
