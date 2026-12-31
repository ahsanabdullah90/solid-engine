"""System-level tables: runtime settings overrides, storage volume cache, backup schedules."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, utcnow


class AppSetting(Base):
    """A user-editable runtime override for a whitelisted config value (see runtime_settings.py)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class VolumeKind(str, enum.Enum):
    FIXED = "FIXED"
    REMOVABLE = "REMOVABLE"
    CLOUD = "CLOUD"


class StorageVolume(Base):
    """Last-known state of a local drive or cloud remote, kept so offline drives stay browsable."""

    __tablename__ = "storage_volumes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    mount_point: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    kind: Mapped[VolumeKind] = mapped_column(
        Enum(VolumeKind, name="volume_kind_enum"), nullable=False
    )
    fs_type: Mapped[str | None] = mapped_column(String(64))
    serial: Mapped[str | None] = mapped_column(String(16))  # of the disk at this mount point
    total_bytes: Mapped[int | None] = mapped_column(BigInteger)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    is_online: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Roots this app paused for a safe eject; re-enabled on reconnect.
    paused_root_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    last_verify: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class BackupJobKind(str, enum.Enum):
    FULL_BACKUP = "FULL_BACKUP"
    RESTIC_SNAPSHOT = "RESTIC_SNAPSHOT"
    RESTIC_CHECK = "RESTIC_CHECK"


class BackupCadence(str, enum.Enum):
    HOURLY = "HOURLY"
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"


class BackupSchedule(Base):
    """A recurring backup task the ARQ worker dispatches when its next UTC slot is due."""

    __tablename__ = "backup_schedules"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    kind: Mapped[BackupJobKind] = mapped_column(
        Enum(BackupJobKind, name="backup_job_kind_enum"), nullable=False
    )
    cadence: Mapped[BackupCadence] = mapped_column(
        Enum(BackupCadence, name="backup_cadence_enum"), nullable=False
    )
    hour: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    minute: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    weekday: Mapped[int] = mapped_column(Integer, default=6, nullable=False)  # 0=Mon … 6=Sun
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SavedSearch(Base):
    """A search kept by name: its words and filters, run again on the files as they are then."""

    __tablename__ = "saved_searches"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    filters: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Conversation(Base):
    """A project chat the owner can come back to. Kept until the owner deletes it."""

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # One scope for its whole life: a project, a category, or (both empty) all files.
    scope_type: Mapped[str | None] = mapped_column(String(16))
    scope_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Set once a turn used something private, and never taken back.
    private: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class ConversationTurn(Base):
    """One question and its answer."""

    __tablename__ = "conversation_turns"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position", name="uq_conversation_turn_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    model_used: Mapped[str] = mapped_column(String(128), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list[dict]] = mapped_column(JSONB, default=list, nullable=False)
    # Every file whose text went into the answer.
    asset_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    # What a sealed or purged file gave was taken out of this answer.
    forgotten: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
