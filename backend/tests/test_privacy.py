from __future__ import annotations

from pathlib import Path

from app.graph.nodes import detect_sensitivity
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
