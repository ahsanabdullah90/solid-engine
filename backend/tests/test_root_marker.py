"""Folder marker: written once, then checked; a missing or foreign marker is refused, never guessed."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from app.services import root_marker


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, str] = {}

    def save(name: str, value: str) -> None:
        store[name] = value

    monkeypatch.setattr(root_marker, "has_secret", lambda name: name in store)
    monkeypatch.setattr(root_marker, "store_secret", save)
    monkeypatch.setattr(root_marker, "read_secret", store.get)


def test_write_then_check_is_ok(tmp_path: Path) -> None:
    rid = str(uuid.uuid4())
    root_marker.write_marker(tmp_path, rid)
    assert root_marker.check_marker(tmp_path, rid) == "ok"


def test_no_marker_is_missing(tmp_path: Path) -> None:
    assert root_marker.check_marker(tmp_path, str(uuid.uuid4())) == "missing"


def test_another_folders_marker_is_refused(tmp_path: Path) -> None:
    root_marker.write_marker(tmp_path, str(uuid.uuid4()))
    assert root_marker.check_marker(tmp_path, str(uuid.uuid4())) == "not_ours"


def test_tampered_marker_is_refused(tmp_path: Path) -> None:
    rid = str(uuid.uuid4())
    root_marker.write_marker(tmp_path, rid)
    marker = tmp_path / root_marker.MARKER_NAME
    data = json.loads(marker.read_text(encoding="utf-8"))
    data["payload"]["root_id"] = str(uuid.uuid4())
    marker.write_text(json.dumps(data), encoding="utf-8")
    assert root_marker.check_marker(tmp_path, rid) == "not_ours"


def test_relocation_skips_a_drive_with_another_serial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rid = str(uuid.uuid4())
    same_path_other_drive = tmp_path / "copy"
    same_path_other_drive.mkdir()
    root_marker.write_marker(same_path_other_drive, rid)
    payload = root_marker.read_marker_payload(same_path_other_drive) or {}
    payload["volume_serial"] = "AAAA1111"
    (same_path_other_drive / root_marker.MARKER_NAME).write_text(
        json.dumps({"payload": payload, "signature": root_marker._sign(payload)}), encoding="utf-8"
    )

    monkeypatch.setattr(root_marker, "drive_variants", lambda old: [same_path_other_drive])
    monkeypatch.setattr("app.services.storage_volumes.drive_volume_serial", lambda path: "BBBB2222")
    assert root_marker.find_relocated_folder(rid, "C:\\Photos") == []

    monkeypatch.setattr("app.services.storage_volumes.drive_volume_serial", lambda path: "AAAA1111")
    assert root_marker.find_relocated_folder(rid, "C:\\Photos") == [str(same_path_other_drive)]


def test_marker_file_is_never_scanned() -> None:
    from app.services.hashing import should_ignore

    assert should_ignore(Path("/x/.solid_root"), Path("/x"), [])
