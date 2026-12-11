"""SQLAlchemy models for the Cloud Reconciliation & Safe Offload Connector.

Tracks indexed remote cloud files (Google Drive / rclone remotes) and
local-vs-cloud reconciliation states so users know exactly what is online,
what needs uploading/updating, and what is 100% checksum-verified safe to
offload from physical drives.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class CloudProvider(str, enum.Enum):
    GOOGLE_DRIVE = "GOOGLE_DRIVE"
    RCLONE_REMOTE = "RCLONE_REMOTE"


class CloudSyncState(str, enum.Enum):
    SYNCED_VERIFIED = "SYNCED_VERIFIED"
    NEEDS_UPLOAD = "NEEDS_UPLOAD"
    NEEDS_CLOUD_UPDATE = "NEEDS_CLOUD_UPDATE"
    REMOTE_ONLY = "REMOTE_ONLY"
    CONFLICT = "CONFLICT"
    LOCAL_OFFLOADED = "LOCAL_OFFLOADED"


class CloudRemoteItem(Base):
    """Cached metadata & checksums of files stored on a cloud remote."""

    __tablename__ = "cloud_remote_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider: Mapped[CloudProvider] = mapped_column(
        Enum(CloudProvider, name="cloud_provider_enum"), nullable=False
    )
    remote_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    remote_file_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    remote_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    md5_checksum: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    sha256_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    web_view_link: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    raw_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    last_indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        Index("ix_cloud_remote_name_path", "remote_name", "remote_path"),
    )


class CloudReconciliationRecord(Base):
    """Latest local-vs-cloud reconciliation status for a local Asset or remote file."""

    __tablename__ = "cloud_reconciliation_records"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    remote_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("assets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    remote_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("cloud_remote_items.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    state: Mapped[CloudSyncState] = mapped_column(
        Enum(CloudSyncState, name="cloud_sync_state_enum"),
        nullable=False,
        index=True,
    )
    local_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    remote_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    local_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    remote_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    local_md5: Mapped[str | None] = mapped_column(String(32), nullable=True)
    remote_md5: Mapped[str | None] = mapped_column(String(32), nullable=True)
    local_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remote_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    safe_to_offload: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    offloaded_quarantine_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        Index("ix_cloud_recon_remote_state", "remote_name", "state"),
    )
