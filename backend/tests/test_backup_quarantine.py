"""Backups include the quarantine folder by default; the setting can leave it out."""

from __future__ import annotations

import pytest

from app.config import settings
from app.modules.backups import runner as backup_runner


def test_quarantine_is_included_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "backup_include_quarantine", True)
    assert settings.quarantine_dir_name not in backup_runner.backup_excluded_dirs()


def test_quarantine_is_left_out_when_the_setting_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "backup_include_quarantine", False)
    assert settings.quarantine_dir_name in backup_runner.backup_excluded_dirs()
