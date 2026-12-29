# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""Nothing that may be the last copy is deleted for good without the owner seeing a warning."""

from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_api_routes import client, pytestmark  # noqa: F401
from test_duplicate_resolve_safety import TEXT, _group

from app.config import settings
from app.db.models import (
    Asset,
    AssetStatus,
    AuditLog,
    DuplicateGroup,
    DuplicateMatchType,
)
from app.db.session import AsyncSessionLocal, engine
from app.main import app
from app.modules.vault import personal_vault as pv
from app.services import quarantine_purge as sa

PHRASE = "PERMANENTLY_PURGE"


@pytest.fixture(autouse=True)
async def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    await engine.dispose(close=False)  # connections another test's event loop left behind
    monkeypatch.setattr(settings, "quarantine_min_age_days", 0)
    monkeypatch.setattr(settings, "vault_original_hold_days", 0)
    yield
    pv.vault_session.lock()


async def _set_aside(client: httpx.AsyncClient, folder: Path) -> tuple[str, Path]:
    """Two copies, one resolved away: the id and path of the one in quarantine."""
    group, ids = await _group(client, folder, ("keep.txt", "extra.txt"))
    await client.post(
        f"/api/duplicates/{group['id']}/resolve", json={"canonical_asset_id": ids["keep.txt"]}
    )
    queue = (await client.get("/api/quarantine/queue")).json()["items"]
    return ids["extra.txt"], Path(queue[0]["quarantine_path"])


async def _warning(client: httpx.AsyncClient, asset_id: str) -> str | None:
    body = await client.post("/api/quarantine/purge-preview", json={"asset_ids": [asset_id]})
    return body.json()["items"][0]["only_copy_warning"]


async def _purge(client: httpx.AsyncClient, asset_id: str, seen: bool = False) -> dict[str, Any]:
    answer = await client.post(
        "/api/quarantine/purge",
        json={
            "asset_ids": [asset_id],
            "confirm_phrase": PHRASE,
            "acknowledged_ids": [asset_id] if seen else [],
        },
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _actions(prefix: str = "P") -> list[tuple[str, str | None]]:
    async with AsyncSessionLocal() as db:
        logs = (await db.scalars(select(AuditLog).order_by(AuditLog.created_at))).all()
    return [
        (x.action_type, x.source_path) for x in logs if x.action_type.startswith(("PURGE", "PERM"))
    ]


async def test_a_copy_whose_twin_is_there_is_purged_without_a_warning(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset_id, quarantined = await _set_aside(client, tmp_path)
    assert await _warning(client, asset_id) is None
    assert (await _purge(client, asset_id))["purged"] == [asset_id]
    assert not quarantined.exists() and (tmp_path / "keep.txt").read_bytes() == TEXT
    assert await _actions() == [
        ("PURGE_STARTED", str(quarantined)),
        ("PERMANENT_PURGE", str(quarantined)),
    ]


@pytest.mark.parametrize("what", ["edited", "gone", "a link into quarantine"])
async def test_without_a_real_twin_it_is_left_until_the_warning_is_seen(
    client: httpx.AsyncClient, tmp_path: Path, what: str
) -> None:
    asset_id, quarantined = await _set_aside(client, tmp_path)
    keep = tmp_path / "keep.txt"
    if what == "edited":
        keep.write_bytes(b"rewritten by the owner")
    else:
        keep.rename(tmp_path / "elsewhere.bin")
    if what == "a link into quarantine":
        try:
            keep.symlink_to(quarantined)
        except OSError:
            pytest.skip("links need permission here")

    assert await _warning(client, asset_id) == sa.TWIN_CHANGED
    result = await _purge(client, asset_id)
    assert result["purged"] == [] and result["skipped"][0]["reason"] == sa.TWIN_CHANGED
    assert quarantined.exists() and await _actions() == []

    assert (await _purge(client, asset_id, seen=True))["purged"] == [asset_id]


async def test_a_twin_changed_after_the_preview_is_read_again_before_the_delete(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    asset_id, quarantined = await _set_aside(client, tmp_path)
    keep = tmp_path / "keep.txt"
    before = keep.stat()
    keep.write_bytes(TEXT.replace(b"same", b"new!"))  # same size, same time: the preview passes
    os.utime(keep, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert await _warning(client, asset_id) is None

    result = await _purge(client, asset_id)
    assert result["skipped"][0]["reason"] == sa.TWIN_CHANGED and quarantined.exists()


async def test_a_near_duplicate_is_named_as_one(client: httpx.AsyncClient, tmp_path: Path) -> None:
    group, ids = await _group(client, tmp_path, ("keep.txt", "extra.txt"))
    async with AsyncSessionLocal() as db:
        row = await db.get(DuplicateGroup, uuid.UUID(group["id"]))
        row.match_type = DuplicateMatchType.NEAR_TEXT
        other = await db.get(Asset, uuid.UUID(ids["extra.txt"]))
        other.sha256 = hashlib.sha256(b"a slightly different text").hexdigest()
        await db.commit()
    (tmp_path / "extra.txt").write_bytes(b"a slightly different text")
    await client.post(
        f"/api/duplicates/{group['id']}/resolve", json={"canonical_asset_id": ids["keep.txt"]}
    )
    assert await _warning(client, ids["extra.txt"]) == sa.NEAR_DUPLICATE


async def test_a_twin_on_a_drive_that_is_not_connected_is_said_so(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    main, other = tmp_path / "main", tmp_path / "other drive"
    main.mkdir()
    other.mkdir()
    asset_id, _ = await _set_aside(client, main)
    (other / "same.txt").write_bytes(TEXT)
    root = await client.post(
        "/api/roots", json={"name": "usb", "root_path": str(other), "local_only": True}
    )
    await client.post(f"/api/roots/{root.json()['id']}/reconcile")
    (main / "keep.txt").rename(main / "elsewhere.bin")
    other.rename(tmp_path / "unplugged")

    assert await _warning(client, asset_id) == sa.NOT_CONNECTED


async def test_a_file_on_an_unplugged_drive_is_not_written_off_as_gone(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    asset_id, _ = await _set_aside(client, drive)
    drive.rename(tmp_path / "unplugged")

    result = await _purge(client, asset_id, seen=True)
    assert result["missing"] == [] and result["purged"] == []
    async with AsyncSessionLocal() as db:
        assert (await db.get(Asset, uuid.UUID(asset_id))).status == AssetStatus.QUARANTINED


@pytest.mark.parametrize(
    ("error", "records"),
    [(PermissionError, ["PURGE_STARTED", "PURGE_FAILED"]), (RuntimeError, ["PURGE_STARTED"])],
)
async def test_every_delete_is_recorded_before_it_happens(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
    records: list[str],
) -> None:
    asset_id, quarantined = await _set_aside(client, tmp_path)

    def stop(self: Path, missing_ok: bool = False) -> None:
        raise error("stopped part way")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", stop)
        try:
            await _purge(client, asset_id)
        except RuntimeError:
            pass  # a crash: the record made before the delete is what is left
    assert quarantined.exists()
    assert await _actions() == [(name, str(quarantined)) for name in records]


# --- The readable original of a sealed file -------------------------------------------------


async def _sealed(client: httpx.AsyncClient, folder: Path) -> tuple[str, Path, Path]:
    """Seal one file: the item id, the readable copy in quarantine and the sealed file."""
    (folder / "passport.txt").write_text("private words", encoding="utf-8")
    root = await client.post(
        "/api/roots", json={"name": "v", "root_path": str(folder), "local_only": True}
    )
    await client.post(f"/api/roots/{root.json()['id']}/reconcile")
    asset = (await client.get("/api/assets")).json()[0]
    await client.post("/api/vault/unlock", json={"passphrase": "correct horse"})
    sealed = await client.post(
        "/api/vault/seal",
        json={"asset_id": asset["id"], "passphrase_again": "correct horse"},
    )
    assert sealed.status_code == 200, sealed.text
    body = sealed.json()
    return (
        body["vault_item_id"],
        Path(body["quarantined_original_path"]),
        Path(body["vault_path"]),
    )


async def _remove(client: httpx.AsyncClient, item_id: str) -> httpx.Response:
    return await client.post(f"/api/vault/readable-originals/{item_id}/remove")


@pytest.mark.parametrize(
    "problem", ["sealed gone", "sealed damaged", "readable edited", "locked", "other passphrase"]
)
async def test_the_readable_copy_is_kept_unless_the_sealed_one_is_proven(
    client: httpx.AsyncClient, tmp_path: Path, problem: str
) -> None:
    item_id, readable, sealed = await _sealed(client, tmp_path)
    if problem == "sealed gone":
        sealed.rename(tmp_path / "lost.bin")
    elif problem == "sealed damaged":
        sealed.write_bytes(sealed.read_bytes()[:-1])
    elif problem == "readable edited":
        readable.write_text("edited after sealing", encoding="utf-8")
    else:
        await client.post("/api/vault/lock")
        if problem == "other passphrase":
            await client.post("/api/vault/unlock", json={"passphrase": "wrong horse!"})
    before = readable.read_bytes()

    answer = await _remove(client, item_id)
    assert answer.status_code == 409, answer.text
    assert readable.read_bytes() == before and await _actions() == []
    assert list(tmp_path.rglob(".open-check-*")) == []


async def test_a_proven_sealed_copy_lets_the_readable_one_go(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    item_id, readable, sealed = await _sealed(client, tmp_path)
    answer = await _remove(client, item_id)
    assert answer.status_code == 200, answer.text
    assert not readable.exists() and sealed.exists()
    assert [name for name, _ in await _actions()] == ["PURGE_STARTED", "PERMANENT_PURGE"]
    assert list(tmp_path.rglob(".open-check-*")) == []


def test_an_age_item_is_checked_by_hash_and_says_it_was_not_opened(tmp_path: Path) -> None:
    folder = tmp_path / ".solid_quarantine" / "vault_originals"
    folder.mkdir(parents=True)
    readable, sealed = folder / "a.txt", tmp_path / "a.age"
    readable.write_bytes(b"plain")
    sealed.write_bytes(b"cipher")
    item = SimpleNamespace(
        id=uuid.uuid4(),
        backend=SimpleNamespace(value="AGE_CLI"),
        original_filename="a.txt",
        original_size_bytes=5,
        sealed_at=datetime.now(UTC),
        quarantined_original_path=str(readable),
        vault_path=str(sealed),
        plaintext_sha256=hashlib.sha256(b"plain").hexdigest(),
        ciphertext_sha256=hashlib.sha256(b"cipher").hexdigest(),
    )
    assert "not tested" in pv.readable_original_status(item, datetime.now(UTC), 0)["note"]
    pv.check_sealed_copy(item, None)
    sealed.write_bytes(b"other!")
    with pytest.raises(pv.VaultError, match="missing or has changed"):
        pv.check_sealed_copy(item, None)


async def test_a_readable_leftover_of_an_interrupted_check_is_removed_at_startup(
    client: httpx.AsyncClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _, readable, sealed = await _sealed(client, tmp_path)
    vault = sealed.parent
    probe = pv.open_check_path(vault)
    leftovers = [probe, probe.with_name(probe.name + ".dec.tmp")]
    others = [vault / "notes.tmp", vault / ".open-check-mine.tmp", vault / f"x{probe.name}"]
    for path in leftovers + others:
        path.write_bytes(b"private words")

    async with app.router.lifespan_context(app):  # what starting the API runs
        pass

    assert not any(path.exists() for path in leftovers)
    assert all(path.exists() for path in [*others, sealed, readable])
    assert "Removed 2 temporary vault check file(s)" in caplog.text
    assert probe.name not in caplog.text


async def test_a_first_seal_that_was_cut_off_is_cleared_too(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    await client.post(
        "/api/roots", json={"name": "v", "root_path": str(tmp_path), "local_only": True}
    )
    vault = tmp_path / settings.vault_dir_name  # no item was ever saved for it
    vault.mkdir()
    leftover = pv.open_check_path(vault)
    leftover.write_bytes(b"private words")

    async with AsyncSessionLocal() as db:
        assert await pv.clear_open_check_leftovers(db) == 1
    assert not leftover.exists()
