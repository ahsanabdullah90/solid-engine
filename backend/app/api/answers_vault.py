"""What the vault routes answer."""

from __future__ import annotations

from app.answer import Answer


class VaultLocked(Answer):
    unlocked: bool
    seconds_remaining: int


class VaultUnlocked(VaultLocked):
    age_cli_available: bool


class VaultStatus(VaultUnlocked):
    default_backend: str
    # A readable copy of a sealed file is still on disk. Said even while locked, without names.
    readable_copies: bool
    # How much is sealed is told only while the vault is unlocked.
    sealed_count: int | None = None
    protected_bytes: int | None = None


class VaultItemRow(Answer):
    id: str
    asset_id: str | None
    original_filename: str
    original_path: str
    vault_path: str
    quarantined_original_path: str | None
    original_size_bytes: int
    encrypted_size_bytes: int
    plaintext_sha256: str
    backend: str
    status: str
    sealed_at: str
    last_decrypted_at: str | None
    last_verified_at: str | None


class VaultCandidateRow(Answer):
    asset_id: str
    filename: str
    abs_path: str
    size_bytes: int
    mime_type: str | None
    root_label: str
    local_only: bool


class SealResult(Answer):
    vault_item_id: str
    vault_path: str
    quarantined_original_path: str
    plaintext_sha256: str
    encrypted_size_bytes: int
    backend: str


class UnsealResult(Answer):
    plaintext_sha256: str
    restored_size_bytes: int
    restored_path: str


class ReadableCopy(Answer):
    vault_item_id: str
    filename: str
    size_bytes: int
    exists: bool
    age_days: int
    hold_days: int
    days_left: int
    ready: bool
    note: str | None


class ReadableCopies(Answer):
    hold_days: int
    items: list[ReadableCopy]


class RemovedCopy(Answer):
    vault_item_id: str
    removed: bool
    freed_bytes: int


class VerifyResult(Answer):
    """A sealed file that is missing answers only `verified` and `reason`."""

    verified: bool
    reason: str | None = None
    vault_item_id: str | None = None
    expected_ciphertext_sha256: str | None = None
    actual_ciphertext_sha256: str | None = None
