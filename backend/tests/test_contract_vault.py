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

from app.api.routes_vault import (
    ReadableCopies,
    RemovedCopy,
    SealResult,
    UnsealResult,
    VaultCandidateRow,
    VaultItemRow,
    VaultLocked,
    VaultStatus,
    VaultUnlocked,
    VerifyResult,
)
from app.config import settings
from app.db.models import Asset, AssetStatus
from app.db.session import AsyncSessionLocal
from app.services.personal_vault import vault_session

PASSPHRASE = "a test passphrase"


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
    assert_answer(VaultUnlocked, unlocked.json())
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
    sealed = await client.post("/api/vault/seal", json={"asset_id": str(asset_id)})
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
