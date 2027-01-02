"""Encrypted Personal Vault service (AES-256-GCM chunked + optional `age` CLI).

Design guarantees:
1. Passphrases and derived keys live strictly in RAM with an auto-lock TTL
   and are never written to PostgreSQL, Redis, or logs.
2. Chunked AES-256-GCM streaming (`SLDVLT01` container) encrypts/decrypts large
   files in bounded memory with per-chunk authenticated nonces and AAD.
3. Zero-data-loss sealing: verifies ciphertext integrity before touching the
   source file, and quarantines the original into `.solid_quarantine/vault_originals/`
   by default rather than silently deleting it.
4. Zero-data-loss unsealing: decrypts to a temporary file, verifies SHA-256
   against `plaintext_sha256`, and atomically restores without clobbering.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import struct
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import WatchedRoot
from app.db.models_vault import VaultItem
from app.move_state import sync_folder
from app.services import long_run
from app.services.executor import (
    SafeExecutionError,
    _verified_move,
    fit_name,
    prefixed_name,
    rename_new,
    temp_name,
)
from app.services.hashing import openable_path

MAGIC = b"SLDVLT01"
DEFAULT_CHUNK_SIZE = 1024 * 1024  # 1 MiB
# OWASP's minimum for scrypt. Each sealed file records the cost it was made with, so files
# sealed with the older, cheaper one still open.
SCRYPT_N = 2**17
SCRYPT_N_UNRECORDED = 2**15
# scrypt needs 128 * r * N bytes (128 MiB here); also the most a file's header can ask for.
SCRYPT_MAXMEM = 256 * 1024 * 1024
SCRYPT_R = 8
SCRYPT_P = 1
PBKDF2_ITERS = 600_000
MAX_IN_MEMORY_PREVIEW_BYTES = 20 * 1024 * 1024  # 20 MiB


class VaultError(Exception):
    """Base error for vault operations."""


class VaultLockedError(VaultError):
    """Raised when an operation requires an unlocked vault session."""


class VaultIntegrityError(VaultError):
    """Raised on authentication tag failure or SHA-256 mismatch."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def compute_file_sha256(path: Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _derive_key(passphrase: str, salt: bytes, kdf: str = "scrypt") -> tuple[bytes, dict[str, Any]]:
    raw = passphrase.encode("utf-8")
    if kdf == "scrypt" and hasattr(hashlib, "scrypt"):
        key = hashlib.scrypt(
            raw,
            salt=salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            maxmem=SCRYPT_MAXMEM,
            dklen=32,
        )
        return key, {"kdf": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P}
    key = hashlib.pbkdf2_hmac("sha256", raw, salt, PBKDF2_ITERS, dklen=32)
    return key, {"kdf": "pbkdf2_sha256", "iterations": PBKDF2_ITERS}


def _derive_key_from_header(passphrase: str, salt: bytes, header: dict[str, Any]) -> bytes:
    raw = passphrase.encode("utf-8")
    kdf = header.get("kdf", "scrypt")
    if kdf == "scrypt":
        return hashlib.scrypt(
            raw,
            salt=salt,
            n=int(header.get("n", SCRYPT_N_UNRECORDED)),
            r=int(header.get("r", SCRYPT_R)),
            p=int(header.get("p", SCRYPT_P)),
            maxmem=SCRYPT_MAXMEM,
            dklen=32,
        )
    if kdf == "pbkdf2_sha256":
        return hashlib.pbkdf2_hmac(
            "sha256",
            raw,
            salt,
            int(header.get("iterations", PBKDF2_ITERS)),
            dklen=32,
        )
    raise VaultIntegrityError(f"Unsupported KDF in vault header: {kdf}")


def _chunk_nonce(base_nonce: bytes, chunk_index: int) -> bytes:
    """XOR the 64-bit chunk counter into the last 8 bytes of the 12-byte nonce."""
    prefix = base_nonce[:4]
    tail = int.from_bytes(base_nonce[4:], "big") ^ chunk_index
    return prefix + tail.to_bytes(8, "big")


def encrypt_file_aes_gcm(
    source_path: Path,
    dest_path: Path,
    passphrase: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> dict[str, Any]:
    """Stream-encrypt `source_path` into `dest_path` using chunked AES-256-GCM."""
    if not passphrase:
        raise VaultError("Passphrase cannot be empty.")

    salt = secrets.token_bytes(16)
    base_nonce = secrets.token_bytes(12)
    key, kdf_meta = _derive_key(passphrase, salt)
    aesgcm = AESGCM(key)

    header_obj = {
        "v": 1,
        "alg": "AES-256-GCM-CHUNKED",
        "chunk_size": chunk_size,
        "salt_hex": salt.hex(),
        "nonce_hex": base_nonce.hex(),
        **kdf_meta,
    }
    header_bytes = json.dumps(header_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")

    tmp_dest = seal_temp(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    plain_hasher = hashlib.sha256()
    cipher_hasher = hashlib.sha256()
    total_plain = 0
    chunk_count = 0

    try:
        with source_path.open("rb") as src, tmp_dest.open("wb") as dst:
            preamble = MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes
            dst.write(preamble)
            cipher_hasher.update(preamble)

            while True:
                plaintext = src.read(chunk_size)
                if not plaintext and chunk_count > 0:
                    break
                plain_hasher.update(plaintext)
                total_plain += len(plaintext)

                nonce = _chunk_nonce(base_nonce, chunk_count)
                aad = header_bytes + struct.pack(">Q", chunk_count)
                ciphertext = aesgcm.encrypt(nonce, plaintext, aad)
                frame = struct.pack(">I", len(ciphertext)) + ciphertext
                dst.write(frame)
                cipher_hasher.update(frame)
                chunk_count += 1
                if not plaintext:
                    break  # Handle 0-byte empty file cleanly

            # Final sentinel frame (length 0) authenticated via trailing tag over chunk_count
            eof_nonce = _chunk_nonce(base_nonce, chunk_count)
            eof_aad = header_bytes + b"EOF" + struct.pack(">Q", chunk_count)
            eof_tag = aesgcm.encrypt(eof_nonce, b"", eof_aad)
            eof_frame = struct.pack(">I", 0) + struct.pack(">I", len(eof_tag)) + eof_tag
            dst.write(eof_frame)
            cipher_hasher.update(eof_frame)

        os.replace(tmp_dest, dest_path)
    except Exception:
        if tmp_dest.exists():
            tmp_dest.unlink(missing_ok=True)
        raise

    return {
        "plaintext_sha256": plain_hasher.hexdigest(),
        "ciphertext_sha256": cipher_hasher.hexdigest(),
        "original_size_bytes": total_plain,
        "encrypted_size_bytes": dest_path.stat().st_size,
        "chunks": chunk_count,
        "kdf": kdf_meta["kdf"],
    }


def _give_name(tmp: Path, dest: Path) -> None:
    """The restored file gets its name, never over a file that appeared there meanwhile."""
    try:
        rename_new(tmp, dest)
    except FileExistsError as exc:
        raise VaultError(
            f"A file named {dest.name} appeared in that folder, so nothing was restored. Try again."
        ) from exc


def decrypt_file_aes_gcm(
    vault_path: Path,
    dest_path: Path,
    passphrase: str,
    expected_plaintext_sha256: str | None = None,
    temp: Path | None = None,
) -> dict[str, Any]:
    """Stream-decrypt a `SLDVLT01` file into `dest_path` and verify integrity."""
    if not passphrase:
        raise VaultError("Passphrase cannot be empty.")

    tmp_dest = temp or dest_path.with_name(temp_name(dest_path.name, ".dec.tmp"))
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    plain_hasher = hashlib.sha256()
    total_plain = 0

    try:
        with vault_path.open("rb") as src, tmp_dest.open("wb") as dst:
            magic = src.read(len(MAGIC))
            if magic != MAGIC:
                raise VaultIntegrityError("Invalid vault file header (magic mismatch).")

            header_len_raw = src.read(4)
            if len(header_len_raw) != 4:
                raise VaultIntegrityError("Truncated vault header length.")
            (header_len,) = struct.unpack(">I", header_len_raw)
            if header_len == 0 or header_len > 65536:
                raise VaultIntegrityError("Corrupt vault header length.")

            header_bytes = src.read(header_len)
            if len(header_bytes) != header_len:
                raise VaultIntegrityError("Truncated vault header payload.")

            header = json.loads(header_bytes.decode("utf-8"))
            salt = bytes.fromhex(header["salt_hex"])
            base_nonce = bytes.fromhex(header["nonce_hex"])
            key = _derive_key_from_header(passphrase, salt, header)
            aesgcm = AESGCM(key)

            chunk_index = 0
            saw_eof = False
            while True:
                len_raw = src.read(4)
                if len(len_raw) != 4:
                    raise VaultIntegrityError("Unexpected EOF before vault terminator.")
                (frame_len,) = struct.unpack(">I", len_raw)

                if frame_len == 0:
                    eof_len_raw = src.read(4)
                    if len(eof_len_raw) != 4:
                        raise VaultIntegrityError("Truncated EOF authentication tag.")
                    (eof_len,) = struct.unpack(">I", eof_len_raw)
                    eof_tag = src.read(eof_len)
                    if len(eof_tag) != eof_len:
                        raise VaultIntegrityError("Truncated EOF tag payload.")
                    eof_nonce = _chunk_nonce(base_nonce, chunk_index)
                    eof_aad = header_bytes + b"EOF" + struct.pack(">Q", chunk_index)
                    try:
                        aesgcm.decrypt(eof_nonce, eof_tag, eof_aad)
                    except InvalidTag as exc:
                        raise VaultIntegrityError(
                            "Decryption failed: wrong passphrase or tampered vault file."
                        ) from exc
                    saw_eof = True
                    break

                ciphertext = src.read(frame_len)
                if len(ciphertext) != frame_len:
                    raise VaultIntegrityError("Truncated encrypted chunk.")
                nonce = _chunk_nonce(base_nonce, chunk_index)
                aad = header_bytes + struct.pack(">Q", chunk_index)
                try:
                    plaintext = aesgcm.decrypt(nonce, ciphertext, aad)
                except InvalidTag as exc:
                    raise VaultIntegrityError(
                        "Decryption failed: wrong passphrase or tampered vault file."
                    ) from exc
                dst.write(plaintext)
                plain_hasher.update(plaintext)
                total_plain += len(plaintext)
                chunk_index += 1

            if not saw_eof or src.read(1):
                raise VaultIntegrityError("Trailing unauthenticated bytes detected.")

        actual_sha = plain_hasher.hexdigest()
        if expected_plaintext_sha256 and not hmac.compare_digest(
            actual_sha, expected_plaintext_sha256
        ):
            raise VaultIntegrityError(
                f"Plaintext SHA-256 mismatch: expected {expected_plaintext_sha256}, got {actual_sha}"
            )

        _give_name(tmp_dest, dest_path)
        return {
            "plaintext_sha256": actual_sha,
            "restored_size_bytes": total_plain,
            "restored_path": str(dest_path),
        }
    except Exception:
        if tmp_dest.exists():
            tmp_dest.unlink(missing_ok=True)
        raise


def opens_with(vault_path: Path, passphrase: str) -> bool | None:
    """Whether the passphrase opens this AES sealed file, judged by its first chunk.

    None when the file cannot be looked at: not there, not readable, or not a sealed file.
    """
    try:
        with vault_path.open("rb") as src:
            if src.read(len(MAGIC)) != MAGIC:
                return None
            (header_len,) = struct.unpack(">I", src.read(4))
            if not 0 < header_len <= 65536:
                return None
            header_bytes = src.read(header_len)
            header = json.loads(header_bytes.decode("utf-8"))
            base_nonce = bytes.fromhex(header["nonce_hex"])
            key = _derive_key_from_header(passphrase, bytes.fromhex(header["salt_hex"]), header)
            (frame_len,) = struct.unpack(">I", src.read(4))
            if not 0 < frame_len <= int(header.get("chunk_size", DEFAULT_CHUNK_SIZE)) + 16:
                return None
            chunk = src.read(frame_len)
            if len(chunk) != frame_len:
                return None
        AESGCM(key).decrypt(_chunk_nonce(base_nonce, 0), chunk, header_bytes + struct.pack(">Q", 0))
    except InvalidTag:
        return False
    except (OSError, ValueError, KeyError, TypeError, struct.error, VaultError):
        return None
    return True


def is_age_cli_available() -> bool:
    return shutil.which("age") is not None


# `age` is ended when it has read and written nothing for this long. A large file on a slow
# drive takes as long as it takes.
AGE_STALL_SECONDS = 10 * 60


def _run_age(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return long_run.run(command, stall=AGE_STALL_SECONDS, watch_bytes=True)
    except long_run.Ended as exc:
        why = "the app was closing" if long_run.closing() else "it stopped making progress"
        raise VaultError(f"`age` was ended because {why}. The file is unchanged.") from exc


def encrypt_file_age_cli(
    source_path: Path,
    dest_path: Path,
    recipient: str,
) -> dict[str, Any]:
    """Encrypt `source_path` using the external `age` CLI with a public recipient key."""
    if not is_age_cli_available():
        raise VaultError("`age` CLI is not installed on PATH. Use AES_256_GCM backend instead.")
    if not recipient:
        raise VaultError("AGE_RECIPIENT public key must be configured for AGE_CLI backend.")

    plain_sha = compute_file_sha256(source_path)
    orig_size = source_path.stat().st_size
    tmp_dest = seal_temp(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        proc = _run_age(
            ["age", "--encrypt", "-r", recipient, "-o", str(tmp_dest), str(source_path)]
        )
        if proc.returncode != 0:
            raise VaultError(f"`age` encryption failed: {proc.stderr.strip()}")
        cipher_sha = compute_file_sha256(tmp_dest)
        os.replace(tmp_dest, dest_path)
    except Exception:
        if tmp_dest.exists():
            tmp_dest.unlink(missing_ok=True)
        raise

    return {
        "plaintext_sha256": plain_sha,
        "ciphertext_sha256": cipher_sha,
        "original_size_bytes": orig_size,
        "encrypted_size_bytes": dest_path.stat().st_size,
        "recipient_prefix": recipient[:16] + "...",
    }


def decrypt_file_age_cli(
    vault_path: Path,
    dest_path: Path,
    identity_file: str,
    expected_plaintext_sha256: str | None = None,
    temp: Path | None = None,
) -> dict[str, Any]:
    """Decrypt an `.age` file using `age --decrypt -i <identity_file>`."""
    if not is_age_cli_available():
        raise VaultError("`age` CLI is not installed on PATH.")
    if not identity_file or not Path(identity_file).is_file():
        raise VaultError("AGE_IDENTITY_FILE is missing or unreadable.")

    tmp_dest = temp or dest_path.with_name(temp_name(dest_path.name, ".dec.tmp"))
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        proc = _run_age(
            ["age", "--decrypt", "-i", identity_file, "-o", str(tmp_dest), str(vault_path)]
        )
        if proc.returncode != 0:
            raise VaultIntegrityError(f"`age` decryption failed: {proc.stderr.strip()}")

        actual_sha = compute_file_sha256(tmp_dest)
        if expected_plaintext_sha256 and not hmac.compare_digest(
            actual_sha, expected_plaintext_sha256
        ):
            raise VaultIntegrityError("Plaintext SHA-256 mismatch after `age` decryption.")

        _give_name(tmp_dest, dest_path)
        return {
            "plaintext_sha256": actual_sha,
            "restored_size_bytes": dest_path.stat().st_size,
            "restored_path": str(dest_path),
        }
    except Exception:
        if tmp_dest.exists():
            tmp_dest.unlink(missing_ok=True)
        raise


@dataclass
class VaultSessionStatus:
    unlocked: bool
    seconds_remaining: int
    age_cli_available: bool
    default_backend: str


class VaultSessionManager:
    """In-memory passphrase holder with automatic TTL lock. Never persists to disk."""

    def __init__(self, default_ttl_seconds: int = 900) -> None:
        self._passphrase: str | None = None
        self._expires_at: float = 0.0
        # The passphrase held opened a sealed file, or was typed twice for a seal.
        self._proven = False
        self.default_ttl_seconds = default_ttl_seconds

    def unlock(self, passphrase: str, ttl_seconds: int | None = None) -> VaultSessionStatus:
        if not passphrase or len(passphrase) < 8:
            raise VaultError("Vault passphrase must be at least 8 characters.")
        ttl = max(60, min(int(ttl_seconds or self.default_ttl_seconds), 7200))
        self._passphrase = passphrase
        self._proven = False
        self._expires_at = time.monotonic() + ttl
        return self.status()

    def lock(self) -> VaultSessionStatus:
        self._passphrase = None
        self._proven = False
        self._expires_at = 0.0
        return self.status()

    def mark_proven(self, passphrase: str) -> None:
        """Kept only if the session still holds this passphrase."""
        if self._holds(passphrase):
            self._proven = True

    def is_proven(self, passphrase: str) -> bool:
        return self._proven and self._holds(passphrase)

    def _holds(self, passphrase: str) -> bool:
        return (
            self.is_unlocked()
            and self._passphrase is not None
            and hmac.compare_digest(self._passphrase.encode("utf-8"), passphrase.encode("utf-8"))
        )

    def get_passphrase(self) -> str:
        if self._passphrase is None or time.monotonic() >= self._expires_at:
            self.lock()
            raise VaultLockedError("Vault is locked. Unlock it first with your passphrase.")
        return self._passphrase

    def is_unlocked(self) -> bool:
        if self._passphrase is None:
            return False
        if time.monotonic() >= self._expires_at:
            self.lock()
            return False
        return True

    def status(self) -> VaultSessionStatus:
        unlocked = self.is_unlocked()
        remaining = max(0, int(self._expires_at - time.monotonic())) if unlocked else 0
        return VaultSessionStatus(
            unlocked=unlocked,
            seconds_remaining=remaining,
            age_cli_available=is_age_cli_available(),
            default_backend="AES_256_GCM",
        )


# The sealed file is opened once into a temporary file to check it, before the original leaves its
# place and before the readable copy is removed. These are the app's own temporary copies, so
# removing one is not a delete of a user's file (AGENTS.md rule 1).
_OPEN_CHECK_LEFTOVER = re.compile(
    r"\.open-check-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\.tmp(\.dec\.tmp)?"
)


def open_check_path(folder: Path) -> Path:
    return folder / f".open-check-{uuid.uuid4()}.tmp"


def _remove_leftovers(folders: set[Path]) -> int:
    removed = 0
    for folder in folders:
        try:
            for path in folder.iterdir():
                if _OPEN_CHECK_LEFTOVER.fullmatch(path.name) and path.is_file():
                    path.unlink()
                    removed += 1
        except OSError:
            continue  # not connected or in use: the next start tries again
    return removed


async def clear_open_check_leftovers(db: AsyncSession) -> int:
    """Remove readable temporary copies that a power cut or a killed process left in a vault.

    Only at startup, when no check can be running.
    """
    folders = {Path(p).parent for p in await db.scalars(select(VaultItem.vault_path))}
    # A first seal that was cut off has no item yet, so each watched folder's vault is looked at too.
    folders |= {
        Path(p) / settings.vault_dir_name for p in await db.scalars(select(WatchedRoot.root_path))
    }
    removed = await asyncio.to_thread(_remove_leftovers, folders)
    if removed:
        logging.getLogger(__name__).warning(
            "Removed %d temporary vault check file(s) left by an interrupted run", removed
        )
    return removed


def resolve_vault_dir(root_path: Path, vault_dir_name: str = ".solid_vault") -> Path:
    vault_dir = root_path / vault_dir_name
    vault_dir.mkdir(parents=True, exist_ok=True)
    return vault_dir


def resolve_non_clobber_path(target: Path) -> Path:
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    for idx in range(1, 1000):
        candidate = target.with_name(fit_name(stem, suffix, after=f"_restored_{idx}"))
        if not candidate.exists():
            return candidate
    raise VaultError(f"Could not find free restore filename near {target}")


def flush_to_disk(path: Path) -> None:
    """Have a new file, its name and its folder's name on the disk."""
    with openable_path(path).open("rb+") as handle:
        os.fsync(handle.fileno())
    sync_folder(path.parent)
    sync_folder(path.parent.parent)


def set_original_aside(source_path: Path, quarantined: Path, plaintext_sha256: str) -> None:
    """Move a sealed file's original into quarantine, unless it changed since it was sealed."""
    try:
        moved, _ = _verified_move(source_path, quarantined)
        if moved != plaintext_sha256:
            _verified_move(quarantined, source_path)
            raise VaultIntegrityError(
                "The file changed while it was being sealed, so it was left where it was."
            )
    except SafeExecutionError as exc:
        raise VaultIntegrityError(f"Could not move the original into quarantine: {exc}") from exc


def set_replaced_aside(target_path: Path, quarantined: Path, restored: Path) -> None:
    """Move the file a restore replaces into quarantine, then the restored file into its place."""
    try:
        _verified_move(target_path, quarantined)
        _verified_move(restored, target_path)
    except SafeExecutionError as exc:
        where = f"The restored file is at {restored if restored.exists() else target_path}."
        if openable_path(quarantined).exists():
            where = f"The file that was in the way is now at {quarantined}. {where}"
        raise VaultIntegrityError(
            f"Could not replace the existing file safely. {where} {exc}"
        ) from exc


def replaced_file_place(target_path: Path) -> Path:
    q_dir = target_path.parent / ".solid_quarantine" / "vault_replaced"
    return resolve_non_clobber_path(q_dir / prefixed_name(f"{uuid.uuid4()}_", target_path.name))


def sealed_place(root_path: Path, vault_dir_name: str, backend: str, item: uuid.UUID) -> Path:
    """Where the sealed copy of an item goes."""
    ext = ".age" if backend == "AGE_CLI" else ".sldvlt"
    return resolve_vault_dir(root_path, vault_dir_name) / f"{item}{ext}"


def seal_temp(sealed: Path) -> Path:
    """What is written while a sealed copy is made."""
    return sealed.with_suffix(sealed.suffix + ".tmp")


def readable_temp(dest: Path) -> Path:
    """A name of its own for the readable copy while it is written, so a cut's leftover is
    known exactly."""
    # "*.solid_tmp" is always ignored, so no scan reads a half-unsealed file.
    return dest.with_name(temp_name(dest.name, f".{uuid.uuid4().hex[:12]}.dec.solid_tmp"))


def seal_copy_on_disk(
    source_path: Path,
    root_path: Path,
    backend: str = "AES_256_GCM",
    passphrase: str | None = None,
    age_recipient: str | None = None,
    vault_dir_name: str = ".solid_vault",
    quarantine_dir_name: str = ".solid_quarantine",
    item_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Make and check the sealed copy, and name the place for the original. Moves nothing."""
    if not source_path.is_file():
        raise VaultError(f"Source file not found: {source_path}")

    item_uuid = item_id or uuid.uuid4()
    vault_path = sealed_place(root_path, vault_dir_name, backend, item_uuid)
    vault_dir = vault_path.parent

    if backend == "AGE_CLI":
        meta = encrypt_file_age_cli(source_path, vault_path, age_recipient or "")
    else:
        if not passphrase:
            raise VaultLockedError("Vault passphrase is required for AES_256_GCM sealing.")
        meta = encrypt_file_aes_gcm(source_path, vault_path, passphrase)

    # Verify ciphertext hash on disk before touching the original file
    disk_cipher_sha = compute_file_sha256(vault_path)
    if not hmac.compare_digest(disk_cipher_sha, meta["ciphertext_sha256"]):
        vault_path.unlink(missing_ok=True)
        raise VaultIntegrityError("Ciphertext verification failed immediately after encryption.")

    if backend != "AGE_CLI" and passphrase:
        # The sealed copy must open back to the same file before the original leaves its place.
        probe = open_check_path(vault_dir)
        try:
            unseal_path_on_disk(
                vault_path,
                probe,
                backend=backend,
                passphrase=passphrase,
                expected_plaintext_sha256=meta["plaintext_sha256"],
            )
        except Exception as exc:
            vault_path.unlink(missing_ok=True)
            raise VaultIntegrityError(
                "The sealed copy did not open back to the same file. The original was not moved."
            ) from exc
        finally:
            probe.unlink(missing_ok=True)

    q_dir = root_path / quarantine_dir_name / "vault_originals"
    q_dest = resolve_non_clobber_path(q_dir / prefixed_name(f"{item_uuid}_", source_path.name))
    try:
        flush_to_disk(vault_path)  # it must outlast a power cut once the original has moved
    except OSError as exc:
        raise VaultIntegrityError(
            f"The sealed copy could not be saved to disk, so nothing was moved: {exc}"
        ) from exc

    return {
        "vault_item_id": item_uuid,
        "vault_path": str(vault_path),
        "quarantined_original_path": str(q_dest),
        "backend": backend,
        **meta,
    }


def readable_original_status(item: Any, now: datetime, hold_days: int) -> dict[str, Any]:
    """The readable quarantine copy of a sealed file: whether it is still there, and the hold left."""
    path = Path(item.quarantined_original_path) if item.quarantined_original_path else None
    exists = bool(path and path.is_file())
    age_days = max(0, (now - item.sealed_at).days)
    return {
        "vault_item_id": str(item.id),
        "filename": item.original_filename,
        "size_bytes": item.original_size_bytes,
        "exists": exists,
        "age_days": age_days,
        "hold_days": hold_days,
        "days_left": max(0, hold_days - age_days),
        "ready": bool(exists and age_days >= hold_days),
        "note": AGE_NOT_OPENED if _is_age(item) else None,
    }


AGE_NOT_OPENED = (
    "Before removal the sealed file is only checked to be unchanged. "
    "Opening it with your age key was not tested."
)


def _is_age(item: Any) -> bool:
    backend = getattr(item, "backend", None)
    return getattr(backend, "value", backend) == "AGE_CLI"


def readable_original_to_remove(item: Any, now: datetime, hold_days: int) -> tuple[Path, int]:
    """The readable copy that may be removed and its size: after the hold, inside vault_originals."""
    status = readable_original_status(item, now, hold_days)
    if not status["exists"]:
        raise VaultError("The readable copy is already gone.")
    if not status["ready"]:
        raise VaultError(
            f"Hold {status['days_left']} more day(s): the readable copy is kept for {hold_days} days."
        )
    path = Path(item.quarantined_original_path).resolve()
    if path.parent.name != "vault_originals" or ".solid_quarantine" not in path.parts:
        raise VaultError("The readable copy is not inside the vault originals folder.")
    return path, path.stat().st_size


def check_sealed_copy(item: Any, passphrase: str | None) -> None:
    """Before the readable copy is deleted: it is the file that was sealed, and the sealed file is
    there, unchanged and (AES) opens back to it. Raises VaultError otherwise. Deletes nothing else.
    """
    readable = Path(item.quarantined_original_path)
    if not hmac.compare_digest(compute_file_sha256(readable), item.plaintext_sha256):
        raise VaultError("The readable copy has changed since it was sealed, so it was kept.")
    sealed = Path(item.vault_path)
    if not sealed.is_file() or not hmac.compare_digest(
        compute_file_sha256(sealed), item.ciphertext_sha256
    ):
        raise VaultError(
            "The sealed copy is missing or has changed, so the readable copy was kept."
        )
    if _is_age(item):
        return  # opening it needs the age key, which may not be on this computer
    if not passphrase:
        raise VaultLockedError(
            "Unlock the vault first: the sealed copy is opened once to check it "
            "before the readable copy is removed."
        )
    _open_once(
        item,
        passphrase,
        "The sealed copy did not open with this passphrase, so the readable copy was kept.",
    )


def _open_once(item: Any, passphrase: str, failed: str) -> None:
    sealed = Path(item.vault_path)
    probe = open_check_path(sealed.parent)
    try:
        unseal_path_on_disk(
            sealed,
            probe,
            passphrase=passphrase,
            expected_plaintext_sha256=item.plaintext_sha256,
        )
    except Exception as exc:
        raise VaultError(failed) from exc
    finally:
        probe.unlink(missing_ok=True)


def open_sealed_copy(item: Any, passphrase: str) -> None:
    """The sealed file is there, unchanged and opens back to what was sealed. Raises VaultError
    otherwise, and for an age item, which cannot be opened here."""
    sealed = Path(item.vault_path)
    if not sealed.is_file() or not hmac.compare_digest(
        compute_file_sha256(sealed), item.ciphertext_sha256
    ):
        raise VaultError("The sealed copy is missing or has changed, so nothing was removed.")
    if _is_age(item):
        raise VaultError(
            "It was sealed with an age key, which cannot be tried here, so nothing was removed."
        )
    _open_once(item, passphrase, "The sealed copy did not open with this passphrase.")


def remove_readable_original(item: Any, now: datetime, hold_days: int) -> tuple[Path, int]:
    """Permanently remove the readable copy. Only after `check_sealed_copy` and the owner's OK."""
    path, size = readable_original_to_remove(item, now, hold_days)
    path.unlink()
    return path, size


def unseal_path_on_disk(
    vault_path: Path,
    target_path: Path,
    backend: str = "AES_256_GCM",
    passphrase: str | None = None,
    age_identity_file: str | None = None,
    expected_plaintext_sha256: str | None = None,
    overwrite: bool = False,
    temp: Path | None = None,
) -> dict[str, Any]:
    """Decrypt a vault item back to disk with SHA-256 verification and no accidental clobber."""
    if not vault_path.is_file():
        raise VaultError(f"Vault artifact missing on disk: {vault_path}")

    # Never clobber: with overwrite, decrypt next to the target first, move the existing file into
    # quarantine (hash-verified), then move the verified restore into place.
    dest = resolve_non_clobber_path(target_path)
    if backend == "AGE_CLI":
        result = decrypt_file_age_cli(
            vault_path=vault_path,
            dest_path=dest,
            identity_file=age_identity_file or "",
            expected_plaintext_sha256=expected_plaintext_sha256,
            temp=temp,
        )
    else:
        if not passphrase:
            raise VaultLockedError("Vault passphrase is required for AES_256_GCM decryption.")
        result = decrypt_file_aes_gcm(
            vault_path=vault_path,
            dest_path=dest,
            passphrase=passphrase,
            expected_plaintext_sha256=expected_plaintext_sha256,
            temp=temp,
        )
    if overwrite and dest != target_path:
        set_replaced_aside(target_path, replaced_file_place(target_path), dest)
        result["restored_path"] = str(target_path)
    return result


# Module-level singleton session manager (RAM-only)
vault_session = VaultSessionManager(default_ttl_seconds=settings.vault_auto_lock_seconds)
