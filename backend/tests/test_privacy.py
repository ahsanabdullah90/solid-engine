from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.sorting.nodes import detect_sensitivity
from app.services import cloud_door, llm_clients
from app.services.privacy import GateAnswer, cloud_filename, is_private_content, is_text_sensitive


def test_keyword_past_old_2000_char_limit_is_found() -> None:
    text = "a" * 2500 + " passport " + "b" * 100
    assert is_text_sensitive(text)


def test_detect_sensitivity_still_uses_the_shared_patterns() -> None:
    assert detect_sensitivity("C:/x/y.pdf", "bank_statement.pdf", "", False)


def test_plain_text_is_not_sensitive() -> None:
    assert not is_text_sensitive("meeting notes about the garden fence")


def test_cloud_filename_drops_folders() -> None:
    assert cloud_filename("C:\\Users\\Someone\\Work\\report.docx") == "report.docx"
    assert cloud_filename("/home/x/Docs/notes.md") == "notes.md"


def test_cloud_filename_scrubs_the_user_name() -> None:
    user = Path.home().name
    if len(user) < 3:
        return
    assert user.lower() not in cloud_filename(f"{user}_invoice.pdf").lower()


def test_private_when_local_only() -> None:
    assert is_private_content(local_only=True, text="")


def test_private_when_sensitive_text() -> None:
    assert is_private_content(local_only=False, text="my password is here")


def test_sensitive_category_private_when_setting_on() -> None:
    assert is_private_content(
        False, "", category_sensitive=True, private_categories_stay_local=True
    )


def test_sensitive_category_not_private_when_setting_off() -> None:
    assert not is_private_content(
        False, "", category_sensitive=True, private_categories_stay_local=False
    )


def test_ordinary_file_is_not_private() -> None:
    assert not is_private_content(False, "garden fence quote")


def test_chat_private_check_sees_keyword_past_2000_characters() -> None:
    from app.modules.chat.rag import context_is_private

    asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        filename="notes.txt",
        ext=".txt",
        full_path="/x/notes.txt",
        extracted_text_preview="a" * 2500 + " passport",
    )
    assert context_is_private(
        [("", asset)],  # type: ignore[list-item]
        scope_sensitive=False,
        local_only_roots=set(),
        sensitive_asset_ids=set(),
    )


def test_chat_private_check_sees_sensitive_category_links() -> None:
    from app.modules.chat.rag import context_is_private

    asset = SimpleNamespace(
        id=uuid.uuid4(),
        root_id=uuid.uuid4(),
        filename="plain.txt",
        ext=".txt",
        full_path="/x/plain.txt",
        extracted_text_preview="",
    )
    assert context_is_private(
        [("", asset)],  # type: ignore[list-item]
        scope_sensitive=False,
        local_only_roots=set(),
        sensitive_asset_ids={asset.id},
    )


def test_duplicate_payload_has_no_folder_path() -> None:
    from app.modules.duplicates import compare as duplicate_compare

    asset = SimpleNamespace(
        filename="quote.pdf",
        ext=".pdf",
        full_path="/clients/secret-project/quote.pdf",
        file_modified_at=None,
        extracted_text_preview="garden",
    )
    payload = duplicate_compare._file_payload(asset)  # type: ignore[arg-type]
    assert payload["filename"] == "quote.pdf"
    assert "secret-project" not in str(payload)


def test_duplicate_privacy_finds_keyword_past_2000_characters() -> None:
    from app.modules.duplicates import compare as duplicate_compare

    asset = SimpleNamespace(
        filename="notes.txt",
        ext=".txt",
        full_path="/x/notes.txt",
        extracted_text_preview="a" * 2500 + " passport",
    )
    root = SimpleNamespace(local_only=False)
    reasons = duplicate_compare.check_cloud_diff_privacy([(asset, root)])  # type: ignore[list-item]
    assert reasons and "passport" in reasons[0]


async def test_sorting_gate_treats_category_linked_file_as_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.sorting import nodes

    async def linked(db: object, asset_id: object) -> bool:
        return True

    monkeypatch.setattr(nodes, "linked_to_private_category", linked)
    monkeypatch.setattr(nodes, "AsyncSessionLocal", _FakeSessionFactory(asset=None))

    async def no_cache(sha: object, fp: object) -> None:
        return None

    monkeypatch.setattr(nodes.sort_cache, "get_cached", no_cache)
    update = await nodes.privacy_gate_node(
        {"asset_id": str(uuid.uuid4()), "filename": "a.pdf", "full_path": "/x/a.pdf", "preview": ""}
    )
    assert update["is_sensitive"] is True


class _FakeDB:
    def __init__(self, asset: object | None) -> None:
        self._asset = asset

    async def get(self, model: object, key: object) -> object | None:
        return self._asset


class _FakeSessionFactory:
    def __init__(self, asset: object | None) -> None:
        self._asset = asset

    def __call__(self) -> _FakeSessionFactory:
        return self

    async def __aenter__(self) -> _FakeDB:
        return _FakeDB(self._asset)

    async def __aexit__(self, *exc: object) -> None:
        return None


def test_consent_rule_only_for_unreadable_images() -> None:
    from app.services.privacy import needs_cloud_consent

    assert needs_cloud_consent(".jpg", "", 40)
    assert needs_cloud_consent(".PNG", "   ", 40)
    assert not needs_cloud_consent(".jpg", "x" * 200, 40)
    assert not needs_cloud_consent(".pdf", "", 40)


async def test_gate_holds_unreadable_image_for_consent(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.sorting import nodes

    async def linked(db: object, asset_id: object) -> bool:
        return False

    async def blocked(db: object, asset: object) -> bool:
        return True

    async def no_cache(sha: object, fp: object) -> None:
        return None

    monkeypatch.setattr(nodes, "linked_to_private_category", linked)
    monkeypatch.setattr(nodes, "cloud_consent_block", blocked)
    monkeypatch.setattr(
        nodes,
        "AsyncSessionLocal",
        _FakeSessionFactory(asset=SimpleNamespace(full_path="/x/IMG_2034.jpg", sha256=None)),
    )
    monkeypatch.setattr(nodes.sort_cache, "get_cached", no_cache)
    update = await nodes.privacy_gate_node(
        {"asset_id": str(uuid.uuid4()), "filename": "IMG_2034.jpg", "full_path": "/x/IMG_2034.jpg"}
    )
    assert update["needs_consent"] is True and update["is_sensitive"] is True


class _ScalarDB:
    def __init__(self, answers: list[object]) -> None:
        self._answers = list(answers)
        self.added: list[object] = []

    async def scalar(self, stmt: object) -> object:
        return self._answers.pop(0)

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None


async def test_rejected_consent_keeps_image_local_without_asking_again() -> None:
    from app.services.privacy import cloud_consent_block

    asset = SimpleNamespace(
        id=uuid.uuid4(), ext=".jpg", filename="IMG_1.jpg", extracted_text_preview=""
    )
    db = _ScalarDB([None, uuid.uuid4()])  # no approval, but a rejection exists
    assert await cloud_consent_block(db, asset)  # type: ignore[arg-type]
    assert db.added == []


async def test_cloud_send_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import routes_proposals
    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus, WatchedRoot

    queued: list[str] = []

    class FakePool:
        async def enqueue_job(self, name: str, *args: str, **_: object) -> None:
            queued.append(name)

        async def aclose(self) -> None:
            return None

    async def fake_create_pool(settings: object, **_: object) -> FakePool:
        return FakePool()

    monkeypatch.setattr("app.services.job_queue.create_pool", fake_create_pool)

    class FakeSession:
        def __init__(self, asset: object, root: object) -> None:
            self.asset, self.root = asset, root
            self.commits = 0

        async def get(self, model: object, key: object, **_: object) -> object:
            if model.__name__ == "AppSetting":
                return None  # no module is switched off
            return self.asset if model.__name__ == "Asset" else self.root

        async def execute(self, stmt: object) -> object:
            # The answer is taken in one statement; other waiting sends are withdrawn too.
            self.answer = stmt.compile().params.get("status")
            return SimpleNamespace(rowcount=1, all=lambda: [])  # nothing opened from the vault

        async def refresh(self, proposal: ActionProposal) -> None:
            proposal.status = self.answer

        async def scalars(self, stmt: object) -> list:
            return []  # no private folder around it

        async def commit(self) -> None:
            self.commits += 1

    root = WatchedRoot(id=uuid.uuid4(), root_path="/r", local_only=False)
    asset = SimpleNamespace(
        id=uuid.uuid4(), root_id=root.id, full_path="/r/a.txt", skipped_steps=[], size_bytes=0
    )

    def proposal() -> ActionProposal:
        return ActionProposal(
            asset_id=asset.id,
            action_type=ProposalActionType.CLOUD_SEND,
            status=ProposalStatus.PROPOSED,
            payload={},
        )

    send = proposal()
    session = FakeSession(asset, root)
    await routes_proposals._decide_cloud_send(session, send, True, False)  # type: ignore[arg-type]
    assert send.status == ProposalStatus.APPROVED and queued == ["classify_asset_job"]

    keep = proposal()
    session = FakeSession(asset, root)
    await routes_proposals._decide_cloud_send(session, keep, False, True)  # type: ignore[arg-type]
    assert keep.status == ProposalStatus.REJECTED
    assert root.local_only is True and queued == ["classify_asset_job"]


async def test_consent_block_skips_non_images_without_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.privacy import cloud_consent_block

    asset = SimpleNamespace(
        id=uuid.uuid4(), ext=".pdf", filename="a.pdf", extracted_text_preview=""
    )

    class NoQueryDB:
        async def scalar(self, stmt: object) -> None:
            raise AssertionError("no database lookup for a non-image")

    assert not await cloud_consent_block(NoQueryDB(), asset)  # type: ignore[arg-type]


async def test_category_link_check_respects_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import runtime_settings

    async def off(db: object, key: str) -> bool:
        return False

    monkeypatch.setattr(runtime_settings, "get_runtime_value", off)

    class NoQueryDB:
        async def scalar(self, stmt: object) -> None:
            raise AssertionError("must not query when the setting is off")

    from app.services.privacy import linked_to_private_category

    assert not await linked_to_private_category(NoQueryDB(), uuid.uuid4())  # type: ignore[arg-type]


@pytest.mark.usefixtures("free_to_spend")
async def test_deepseek_payload_has_file_name_but_no_folder_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    async def create(**kw: Any) -> Any:
        seen.update(kw)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )

    class FakeOpenAI:
        def __init__(self, **kw: Any) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    monkeypatch.setattr(cloud_door, "AsyncOpenAI", FakeOpenAI)
    await llm_clients.classify_with_deepseek(
        answer=GateAnswer(private=False),
        about=[uuid.uuid4()],
        filename="invoice.pdf",
        full_path="/clients/secret-project/invoice.pdf",
        preview="hello",
        candidates=[],
    )
    payload = seen["messages"][1]["content"]
    assert "invoice.pdf" in payload
    assert "secret-project" not in payload
    assert "full_path" not in payload
