"""The backup places offered on the Backups page."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.db.models_system import VolumeKind
from app.modules.backups import place
from app.services import storage_volumes


def test_a_drive_that_is_a_cloud_folder_is_offered_once(monkeypatch: pytest.MonkeyPatch) -> None:
    def volume(mount: str) -> SimpleNamespace:
        return SimpleNamespace(
            mount_point=mount, label=mount, kind=VolumeKind.REMOVABLE, total_bytes=10, used_bytes=1
        )

    monkeypatch.setattr(place.os.path, "splitdrive", lambda p: ("C:", p))
    monkeypatch.setattr(
        storage_volumes, "detect_local_volumes", lambda: [volume("E:\\"), volume("G:\\")]
    )
    monkeypatch.setattr(
        place, "detect_cloud_sync_folders", lambda: [{"name": "Google Drive", "path": "G:\\"}]
    )

    offered = place.suggest_backup_places()

    assert [d["path"] for d in offered["drives"]] == ["E:\\"]
    assert [c["path"] for c in offered["cloud_folders"]] == ["G:\\"]
