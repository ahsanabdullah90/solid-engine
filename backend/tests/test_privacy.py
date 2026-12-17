from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.graph.nodes import detect_sensitivity
from app.services import llm_clients
from app.services.privacy import cloud_filename, is_private_content, is_text_sensitive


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

    monkeypatch.setattr(llm_clients, "AsyncOpenAI", FakeOpenAI)
    await llm_clients.classify_with_deepseek(
        filename="invoice.pdf",
        full_path="/clients/secret-project/invoice.pdf",
        preview="hello",
        candidates=[],
    )
    payload = seen["messages"][1]["content"]
    assert "invoice.pdf" in payload
    assert "secret-project" not in payload
    assert "full_path" not in payload
