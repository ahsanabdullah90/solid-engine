"""Tests for the Encrypted Personal Vault drop-in module.

Covers:
1. Chunked AES-256-GCM encryption + decryption round-trip with SHA-256 verification.
2. Wrong passphrase and tampered ciphertext rejection.
3. Empty (0-byte) file handling.
4. Zero-data-loss sealing (quarantines original instead of deleting) + non-clobber restore.
5. Shred removed; originals move to a hash-verified quarantine; overwrite never clobbers.
6. RAM-only VaultSessionManager unlock/lock/TTL expiration.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.vault.personal_vault import (
    VaultError,
    VaultIntegrityError,
    VaultLockedError,
    VaultSessionManager,
    decrypt_file_aes_gcm,
    encrypt_file_aes_gcm,
    readable_original_status,
    remove_readable_original,
    seal_copy_on_disk,
    set_original_aside,
    unseal_path_on_disk,
)


def _seal_steps(source_path, root_path, backend="AES_256_GCM", passphrase=None):
    """The two steps the vault takes: make and check the sealed copy, then set the original aside."""
    result = seal_copy_on_disk(source_path, root_path, backend, passphrase)
    aside = Path(result["quarantined_original_path"])
    set_original_aside(source_path, aside, result["plaintext_sha256"])
    return result


def test_aes_gcm_roundtrip_multi_chunk(tmp_path: Path) -> None:
    src = tmp_path / "passport_scan.bin"
    # 2.5 chunks with small chunk_size=1024 to test multi-chunk nonce derivation
    payload = os.urandom(2600)
    src.write_bytes(payload)

    vault_file = tmp_path / "vault" / "item.sldvlt"
    restored = tmp_path / "restored_passport.bin"

    meta = encrypt_file_aes_gcm(
        src, vault_file, passphrase="correct-horse-battery", chunk_size=1024
    )
    assert meta["chunks"] == 3
    assert vault_file.is_file()

    out = decrypt_file_aes_gcm(
        vault_file,
        restored,
        passphrase="correct-horse-battery",
        expected_plaintext_sha256=meta["plaintext_sha256"],
    )
    assert restored.read_bytes() == payload
    assert out["plaintext_sha256"] == meta["plaintext_sha256"]


def test_wrong_passphrase_rejected(tmp_path: Path) -> None:
    src = tmp_path / "tax_2025.txt"
    src.write_text("confidential tax return", encoding="utf-8")
    vault_file = tmp_path / "tax.sldvlt"

    encrypt_file_aes_gcm(src, vault_file, passphrase="my-strong-passphrase")

    with pytest.raises(VaultIntegrityError):
        decrypt_file_aes_gcm(vault_file, tmp_path / "out.txt", passphrase="wrong-passphrase")
    assert not (tmp_path / "out.txt").exists()


def test_tampered_ciphertext_rejected(tmp_path: Path) -> None:
    src = tmp_path / "id_card.txt"
    src.write_text("national id number 12345", encoding="utf-8")
    vault_file = tmp_path / "id.sldvlt"

    encrypt_file_aes_gcm(src, vault_file, passphrase="vault-pass-99")

    # Flip one byte near the middle of the ciphertext
    data = bytearray(vault_file.read_bytes())
    data[-20] ^= 0xFF
    vault_file.write_bytes(bytes(data))

    with pytest.raises(VaultIntegrityError):
        decrypt_file_aes_gcm(vault_file, tmp_path / "out.txt", passphrase="vault-pass-99")


def test_empty_file_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "empty.txt"
    src.write_bytes(b"")
    vault_file = tmp_path / "empty.sldvlt"
    restored = tmp_path / "empty_restored.txt"

    meta = encrypt_file_aes_gcm(src, vault_file, passphrase="empty-passphrase-1")
    decrypt_file_aes_gcm(
        vault_file,
        restored,
        passphrase="empty-passphrase-1",
        expected_plaintext_sha256=meta["plaintext_sha256"],
    )
    assert restored.read_bytes() == b""


def test_seal_quarantines_original_and_unseal_does_not_clobber(tmp_path: Path) -> None:
    root = tmp_path / "personal_root"
    root.mkdir()
    secret = root / "medical_report.pdf"
    secret.write_bytes(b"%PDF-1.4 sensitive medical data")

    sealed = _seal_steps(
        source_path=secret,
        root_path=root,
        backend="AES_256_GCM",
        passphrase="zero-loss-passphrase",
    )
    # Original moved to quarantine, not deleted
    assert not secret.exists()
    assert sealed["quarantined_original_path"] is not None
    assert Path(sealed["quarantined_original_path"]).is_file()
    assert Path(sealed["vault_path"]).is_file()

    # Place a new file at original path to verify non-clobber restore
    secret.write_bytes(b"newer file at same path")
    restored = unseal_path_on_disk(
        vault_path=Path(sealed["vault_path"]),
        target_path=secret,
        backend="AES_256_GCM",
        passphrase="zero-loss-passphrase",
        expected_plaintext_sha256=sealed["plaintext_sha256"],
        overwrite=False,
    )
    restored_path = Path(restored["restored_path"])
    assert restored_path != secret
    assert restored_path.read_bytes() == b"%PDF-1.4 sensitive medical data"
    assert secret.read_bytes() == b"newer file at same path"


def test_shred_was_removed_and_original_moves_to_verified_quarantine(tmp_path: Path) -> None:
    import inspect

    assert "shred_original" not in inspect.signature(seal_copy_on_disk).parameters
    root = tmp_path / "root"
    root.mkdir()
    doc = root / "private.key"
    doc.write_text("PRIVATE KEY MATERIAL", encoding="utf-8")

    sealed = _seal_steps(
        source_path=doc, root_path=root, backend="AES_256_GCM", passphrase="strong-vault-pass"
    )
    assert not doc.exists()
    moved = Path(sealed["quarantined_original_path"])
    assert moved.read_text(encoding="utf-8") == "PRIVATE KEY MATERIAL"
    assert ".solid_quarantine" in moved.parts


def _sealed_item(original: Path, days_old: int, now: datetime | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        original_filename=original.name,
        original_size_bytes=original.stat().st_size,
        quarantined_original_path=str(original),
        sealed_at=(now or datetime.now(UTC)) - timedelta(days=days_old),
    )


def test_readable_copy_needs_the_hold_first(tmp_path: Path) -> None:
    root = tmp_path / "root" / ".solid_quarantine" / "vault_originals"
    root.mkdir(parents=True)
    original = root / "a.pdf"
    original.write_bytes(b"readable")
    now = datetime.now(UTC)

    young = readable_original_status(_sealed_item(original, 3, now), now, 7)
    assert young["exists"] and not young["ready"] and young["days_left"] == 4
    with pytest.raises(VaultError, match=r"Hold 4 more day"):
        remove_readable_original(_sealed_item(original, 3, now), now, 7)
    assert original.exists()

    old = readable_original_status(_sealed_item(original, 8, now), now, 7)
    assert old["ready"]


def test_removal_after_the_hold_deletes_only_the_readable_copy(tmp_path: Path) -> None:
    root = tmp_path / "root" / ".solid_quarantine" / "vault_originals"
    root.mkdir(parents=True)
    original = root / "a.pdf"
    original.write_bytes(b"readable")
    vault_file = tmp_path / "a.sldvlt"
    vault_file.write_bytes(b"encrypted")
    item = _sealed_item(original, 8)

    path, size = remove_readable_original(item, datetime.now(UTC), 7)

    assert path == original.resolve() and size == 8
    assert not original.exists()
    assert vault_file.exists()  # the sealed copy is never touched


def test_removal_refuses_a_copy_outside_vault_originals(tmp_path: Path) -> None:
    loose = tmp_path / ".solid_quarantine" / "2026-01-01" / "a.pdf"
    loose.parent.mkdir(parents=True)
    loose.write_bytes(b"x")
    with pytest.raises(VaultError, match="vault originals"):
        remove_readable_original(_sealed_item(loose, 30), datetime.now(UTC), 7)
    assert loose.exists()


def test_unseal_overwrite_moves_existing_file_to_quarantine_never_clobbers(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    doc = root / "id.txt"
    doc.write_text("original", encoding="utf-8")
    sealed = _seal_steps(
        source_path=doc, root_path=root, backend="AES_256_GCM", passphrase="strong-vault-pass"
    )
    doc.write_text("newer content", encoding="utf-8")

    restored = unseal_path_on_disk(
        vault_path=Path(sealed["vault_path"]),
        target_path=doc,
        backend="AES_256_GCM",
        passphrase="strong-vault-pass",
        expected_plaintext_sha256=sealed["plaintext_sha256"],
        overwrite=True,
    )
    assert Path(restored["restored_path"]) == doc
    assert doc.read_text(encoding="utf-8") == "original"
    kept = list((root / ".solid_quarantine" / "vault_replaced").iterdir())
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "newer content"


def test_session_manager_unlock_lock_and_ttl() -> None:
    mgr = VaultSessionManager(default_ttl_seconds=60)
    assert not mgr.is_unlocked()
    with pytest.raises(VaultLockedError):
        mgr.get_passphrase()

    mgr.unlock("my-secret-passphrase", ttl_seconds=60)
    assert mgr.is_unlocked()
    assert mgr.get_passphrase() == "my-secret-passphrase"

    # Simulate expiry
    mgr._expires_at = time.monotonic() - 1
    assert not mgr.is_unlocked()
    with pytest.raises(VaultLockedError):
        mgr.get_passphrase()
