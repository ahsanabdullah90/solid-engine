"""A cloud is one set up in rclone under one name; what a purge removes is read again first.

rclone is made up here: these tests have not run the real program.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.db.models import AuditLog
from app.services import cloud_trust, rclone
from app.services import quarantine_purge as purge

REAL_KINDS = cloud_trust.remote_kinds  # before the fixture that makes every name a cloud


def _proc(out: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, "")


@pytest.fixture
def two_clouds(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = "gdrive: drive\nhome:   alias\ndisk:   local\n"
    monkeypatch.setattr(cloud_trust, "remote_kinds", REAL_KINDS)
    monkeypatch.setattr(rclone, "available", lambda: True)
    monkeypatch.setattr(rclone, "list_remote_kinds", lambda: _proc(listing))


@pytest.mark.parametrize("name", ["gdrive", "gdrive:", " gdrive : "])
async def test_one_cloud_has_one_name(two_clouds: None, name: str) -> None:
    assert cloud_trust.clean_remote(name) == "gdrive"
    assert await cloud_trust.why_not_a_cloud(name, holds_a_copy=True) is None


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("D", "drive letter"),
        ("d:", "drive letter"),
        ("GDrive", "no cloud set up"),
        (":local", "no cloud set up"),
        ("home", "points at a folder"),
        ("disk", "points at a folder"),
    ],
)
async def test_what_is_not_a_cloud_takes_no_file(two_clouds: None, name: str, words: str) -> None:
    assert words in (await cloud_trust.why_not_a_cloud(name, holds_a_copy=True) or "")


async def test_nothing_is_used_when_rclone_cannot_say(
    two_clouds: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rclone, "list_remote_kinds", lambda: _proc(code=1))
    assert await cloud_trust.why_not_a_cloud("gdrive", holds_a_copy=True) == cloud_trust.NO_KINDS


def test_a_first_upload_replaces_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(rclone, "_run", lambda args, **_: ran.append(list(args)) or _proc())
    rclone.copy_file("a", "r:a", new_only=True)
    rclone.copy_file("a", "r:a")
    assert ran == [
        ["copyto", "--ignore-existing", "--immutable", "a", "r:a"],
        ["copyto", "a", "r:a"],
    ]


class _DB:
    def __init__(self, asset: Any, root: Any, record: Any = None) -> None:
        self.asset, self.root, self.record = asset, root, record
        self.added: list[Any] = []

    async def get(self, model: object, key: object) -> Any:
        return self.asset if model is purge.Asset else self.root

    async def scalar(self, stmt: object) -> Any:
        return self.record

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None


def _set_aside(tmp_path: Path, folder: str, text: bytes) -> tuple[Any, Path, Any]:
    path = tmp_path / ".solid_quarantine" / folder / "a.txt"
    path.parent.mkdir(parents=True)
    path.write_bytes(text)
    asset = SimpleNamespace(
        id="a1",
        root_id="r1",
        filename="a.txt",
        full_path=str(path),
        size_bytes=len(text),
        sha256=hashlib.sha256(text).hexdigest(),
        status=None,
    )
    return asset, path, SimpleNamespace(root_path=str(tmp_path))


async def _purge(monkeypatch: pytest.MonkeyPatch, db: _DB, **kwargs: Any) -> dict[str, Any]:
    async def nothing(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(purge, "purge_check", nothing)
    monkeypatch.setattr(purge, "forget_content", nothing)
    return await purge.purge_quarantined_assets(
        db,  # type: ignore[arg-type]
        asset_ids=[db.asset.id],
        confirm_phrase=purge.PURGE_CONFIRM_PHRASE,
        acknowledged_ids=[db.asset.id],
        **kwargs,
    )


async def test_a_changed_quarantine_copy_of_an_offloaded_file_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset, path, root = _set_aside(tmp_path, "cloud_offload", b"what went up")
    record = SimpleNamespace(remote_sha256=asset.sha256, remote_md5=None)
    path.write_bytes(b"edited since")

    result = await _purge(monkeypatch, _DB(asset, root, record))

    assert path.exists() and result["skipped"][0]["reason"] == purge.SET_ASIDE_CHANGED


async def test_an_offloaded_file_that_is_still_the_cloud_copy_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset, path, root = _set_aside(tmp_path, "cloud_offload", b"what went up")
    md5 = hashlib.md5(b"what went up").hexdigest()
    record = SimpleNamespace(remote_sha256=None, remote_md5=md5)

    result = await _purge(monkeypatch, _DB(asset, root, record))

    assert not path.exists() and result["purged"] == ["a1"]


async def test_a_file_changed_after_its_warning_is_shown_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset, path, root = _set_aside(tmp_path, "2026-01-01", b"first")
    shown = purge._seen_as(path)
    path.write_bytes(b"another, longer")
    db = _DB(asset, root)

    result = await _purge(monkeypatch, db, seen_as={"a1": shown})
    assert path.exists() and result["skipped"][0]["reason"] == purge.SEEN_CHANGED
    assert not [o for o in db.added if isinstance(o, AuditLog)]

    result = await _purge(monkeypatch, db, seen_as={"a1": purge._seen_as(path)})
    assert not path.exists() and result["purged"] == ["a1"]
