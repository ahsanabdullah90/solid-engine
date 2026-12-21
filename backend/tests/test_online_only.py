"""Cloud placeholder (online-only) files are detected from file attributes and never opened by default."""

from __future__ import annotations

from types import SimpleNamespace

from app.config import settings
from app.services.hashing import is_online_only


def test_placeholder_attributes_are_detected() -> None:
    assert is_online_only(SimpleNamespace(st_file_attributes=0x400000))
    assert is_online_only(SimpleNamespace(st_file_attributes=0x1000))
    assert is_online_only(SimpleNamespace(st_flags=0x40000000))
    assert not is_online_only(SimpleNamespace(st_file_attributes=0x20))  # plain archive bit
    assert not is_online_only(SimpleNamespace())


def test_the_setting_defaults_to_never_downloading() -> None:
    assert settings.read_online_only_files is False
