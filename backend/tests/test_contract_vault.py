# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""The answers of the Vault screen match their response models."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from contract import assert_answer
from test_contract_quarantine import _watched, client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.config import settings
from app.db.models import Asset, AssetStatus
from app.db.session import AsyncSessionLocal
from app.modules.vault import routes as routes_vault
from app.modules.vault.personal_vault import vault_session
from app.modules.vault.routes import (
    ReadableCopies,
    RemovedCopy,
    SealResult,
    UnsealResult,
    VaultCandidateRow,
    VaultItemRow,
    VaultLocked,
    VaultStatus,
    VaultUnlockResult,
    VerifyResult,
)

PASSPHRASE = "a test passphrase"
OTHER = "another phrase"


@pytest.fixture(autouse=True)
def locked() -> Iterator[None]:
    vault_session.lock()
    yield
    vault_session.lock()


async def test_how_much_is_sealed_is_told_only_while_unlocked(
    client: httpx.AsyncClient,
) -> None:
    status = (await client.get("/api/vault/status")).json()
    assert_answer(VaultStatus, status)
    assert not {"sealed_count", "protected_bytes", "readable_copies"} & status.keys()
    asked = (await client.get("/api/vault/status?readable_copies=true")).json()
    assert_answer(VaultStatus, asked)
    assert asked["readable_copies"] is False
    unlocked = await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})
    assert_answer(VaultUnlockResult, unlocked.json())
    status = (await client.get("/api/vault/status")).json()
    assert_answer(VaultStatus, status)
    assert (status["sealed_count"], status["protected_bytes"]) == (0, 0)
    assert_answer(VaultLocked, (await client.post("/api/vault/lock")).json())


async def test_seal_verify_restore_and_remove(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "private"
    folder.mkdir()
    asset_id = (await _watched(client, folder, "passport.txt"))["passport.txt"]
    async with AsyncSessionLocal() as db:  # as it is after indexing
        (await db.get(Asset, uuid.UUID(asset_id))).status = AssetStatus.INBOX
        await db.commit()
    await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})
    candidates = (await client.get("/api/vault/candidates")).json()
    assert candidates
    for row in candidates:
        assert_answer(VaultCandidateRow, row)
    sealed = await client.post(
        "/api/vault/seal", json={"asset_id": str(asset_id), "passphrase_again": PASSPHRASE}
    )
    assert sealed.status_code == 200, sealed.text
    assert_answer(SealResult, sealed.json())
    item = sealed.json()["vault_item_id"]
    for row in (await client.get("/api/vault/items")).json():
        assert_answer(VaultItemRow, row)

    vault_session.lock()
    status = (await client.get("/api/vault/status?readable_copies=true")).json()
    assert status["readable_copies"] is True and "sealed_count" not in status

    def refused(self: Path) -> bool:
        raise PermissionError("refused")

    with monkeypatch.context() as refusing:
        refusing.setattr(Path, "is_file", refused)
        status = await client.get("/api/vault/status?readable_copies=true")
    assert status.status_code == 200, status.text
    assert status.json()["readable_copies"] is True

    await client.post("/api/vault/unlock", json={"passphrase": PASSPHRASE})
    verified = (await client.get(f"/api/vault/verify/{item}")).json()
    assert_answer(VerifyResult, verified)
    assert verified["verified"] is True
    restored = await client.post(f"/api/vault/unseal/{item}", json={"overwrite": False})
    assert restored.status_code == 200, restored.text
    assert_answer(UnsealResult, restored.json())

    monkeypatch.setattr(settings, "vault_original_hold_days", 0)
    copies = (await client.get("/api/vault/readable-originals")).json()
    assert_answer(ReadableCopies, copies)
    removed = await client.post(f"/api/vault/readable-originals/{item}/remove")
    assert removed.status_code == 200, removed.text
    assert_answer(RemovedCopy, removed.json())
    assert (await client.get("/api/vault/status?readable_copies=true")).json()[
        "readable_copies"
    ] is False

    Path(sealed.json()["vault_path"]).rename(tmp_path / "moved")
    missing = (await client.get(f"/api/vault/verify/{item}")).json()
    assert_answer(VerifyResult, missing)
    assert missing == {"verified": False, "reason": "Vault file missing on disk."}


async def _private(client: httpx.AsyncClient, folder: Path) -> dict[str, str]:
    folder.mkdir()
    ids = await _watched(client, folder, "one.txt", "two.txt", "three.txt")
    async with AsyncSessionLocal() as db:
        for asset_id in ids.values():
            (await db.get(Asset, uuid.UUID(asset_id))).status = AssetStatus.INBOX
        await db.commit()
    return ids


async def _seal(client: httpx.AsyncClient, asset_id: str, **more: str) -> httpx.Response:
    return await client.post("/api/vault/seal", json={"asset_id": asset_id, **more})


async def _unlock(client: httpx.AsyncClient, passphrase: str) -> dict:
    await client.post("/api/vault/lock")
    return (await client.post("/api/vault/unlock", json={"passphrase": passphrase})).json()


async def test_one_typed_passphrase_is_not_enough_for_a_new_one(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    ids = await _private(client, tmp_path / "private")
    await _unlock(client, PASSPHRASE)
    asked = await _seal(client, ids["one.txt"])
    assert asked.status_code == 428
    assert asked.json()["detail"].startswith("Nothing is sealed yet")
    assert (await _seal(client, ids["one.txt"], passphrase_again=OTHER)).status_code == 409
    assert (tmp_path / "private" / "one.txt").exists()
    assert (await _seal(client, ids["one.txt"], passphrase_again=PASSPHRASE)).status_code == 200

    wrong = await _unlock(client, OTHER)
    assert (wrong["unlocked"], wrong["opened"], wrong["tried"]) == (True, 0, 1)
    asked = await _seal(client, ids["two.txt"])
    assert asked.status_code == 428
    assert "opens none of your 1 sealed file" in asked.json()["detail"]
    assert (await _seal(client, ids["two.txt"], passphrase_again=PASSPHRASE)).status_code == 409
    assert (tmp_path / "private" / "two.txt").exists()
    assert (await _seal(client, ids["two.txt"], passphrase_again=OTHER)).status_code == 200


async def test_a_passphrase_that_opens_any_sealed_file_may_seal(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _private(client, tmp_path / "private")
    await _unlock(client, PASSPHRASE)
    await _seal(client, ids["one.txt"], passphrase_again=PASSPHRASE)
    await _unlock(client, OTHER)  # the newest sealed file gets another one
    assert (await _seal(client, ids["two.txt"], passphrase_again=OTHER)).status_code == 200

    older = await _unlock(client, PASSPHRASE)
    assert (older["opened"], older["tried"], older["newest_only"]) == (1, 2, False)
    assert (await _seal(client, ids["three.txt"])).status_code == 200

    monkeypatch.setattr(routes_vault, "PASSPHRASE_TRIES", 1)
    newest = await _unlock(client, OTHER)
    assert (newest["opened"], newest["tried"], newest["newest_only"]) == (0, 1, True)


async def test_the_proof_is_kept_until_the_lock(client: httpx.AsyncClient, tmp_path: Path) -> None:
    ids = await _private(client, tmp_path / "private")
    await _unlock(client, PASSPHRASE)
    await _seal(client, ids["one.txt"], passphrase_again=PASSPHRASE)
    for sealed in (tmp_path / "private").rglob("*.sldvlt"):
        sealed.rename(tmp_path / sealed.name)
    # Proven by the seal: nothing is looked at or asked again.
    assert (await _seal(client, ids["two.txt"])).status_code == 200

    for sealed in (tmp_path / "private").rglob("*.sldvlt"):
        sealed.rename(tmp_path / sealed.name)
    assert (await _unlock(client, PASSPHRASE))["tried"] == 0
    asked = await _seal(client, ids["three.txt"])
    assert asked.status_code == 428
    assert asked.json()["detail"].startswith("None of your sealed files can be looked at")

    # A check that ends late proves nothing about a passphrase the session no longer holds.
    vault_session.mark_proven(OTHER)
    assert not vault_session.is_proven(PASSPHRASE) and not vault_session.is_proven(OTHER)


@pytest.mark.parametrize("path", ["items", "candidates", "readable-originals"])
async def test_the_lists_need_an_unlocked_vault(path: str, client: httpx.AsyncClient) -> None:
    assert (await client.get(f"/api/vault/{path}")).status_code == 409
    await _unlock(client, PASSPHRASE)
    assert (await client.get(f"/api/vault/{path}")).status_code == 200
