"""SQLAlchemy model for the Encrypted Personal Vault drop-in module.

Tracks files sealed into `.solid_vault/` with either built-in chunked
AES-256-GCM or the optional `age` CLI. Never stores passphrases or keys.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class VaultBackend(str, enum.Enum):
    AES_256_GCM = "AES_256_GCM"
    AGE_CLI = "AGE_CLI"


class VaultItemStatus(str, enum.Enum):
    SEALED = "SEALED"
    RESTORED = "RESTORED"
    ERROR = "ERROR"


class VaultItem(Base):
    """Metadata record for an encrypted personal file stored in `.solid_vault/`."""

    __tablename__ = "vault_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("assets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    original_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    vault_path: Mapped[str] = mapped_column(String(2048), nullable=False, unique=True)
    quarantined_original_path: Mapped[str | None] = mapped_column(
        String(2048), nullable=True
    )
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    original_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    encrypted_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    plaintext_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ciphertext_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    backend: Mapped[VaultBackend] = mapped_column(
        Enum(VaultBackend, name="vault_backend_enum"),
        nullable=False,
        default=VaultBackend.AES_256_GCM,
    )
    status: Mapped[VaultItemStatus] = mapped_column(
        Enum(VaultItemStatus, name="vault_item_status_enum"),
        nullable=False,
        default=VaultItemStatus.SEALED,
    )
    crypto_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    sealed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    last_decrypted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index("ix_vault_items_status_sealed_at", "status", "sealed_at"),
    )
