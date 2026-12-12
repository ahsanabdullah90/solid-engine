"""Tests for the Encrypted Personal Vault drop-in module.

Covers:
1. Chunked AES-256-GCM encryption + decryption round-trip with SHA-256 verification.
2. Wrong passphrase and tampered ciphertext rejection.
3. Empty (0-byte) file handling.
4. Zero-data-loss sealing (quarantines original instead of deleting) + non-clobber restore.
5. Guarded shred confirmation token enforcement.
6. RAM-only VaultSessionManager unlock/lock/TTL expiration.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.services.personal_vault import (
    SHRED_CONFIRM_TOKEN,
    VaultError,
    VaultIntegrityError,
    VaultLockedError,
    VaultSessionManager,
    decrypt_file_aes_gcm,
    encrypt_file_aes_gcm,
    seal_path_on_disk,
    unseal_path_on_disk,
)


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

    sealed = seal_path_on_disk(
        source_path=secret,
        root_path=root,
        backend="AES_256_GCM",
        passphrase="zero-loss-passphrase",
        quarantine_original=True,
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


def test_shred_requires_explicit_confirm_token(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    doc = root / "private.key"
    doc.write_text("PRIVATE KEY MATERIAL", encoding="utf-8")

    with pytest.raises(VaultError, match=SHRED_CONFIRM_TOKEN):
        seal_path_on_disk(
            source_path=doc,
            root_path=root,
            backend="AES_256_GCM",
            passphrase="strong-vault-pass",
            shred_original=True,
            confirm_token="WRONG_TOKEN",
        )
    assert doc.is_file()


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
