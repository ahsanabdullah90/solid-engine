from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, utcnow


class ExpiryStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    RENEWED = "RENEWED"
    DISMISSED = "DISMISSED"


class TrackedExpiry(Base):
    """Tracks expiration and renewal dates extracted locally from personal/project documents."""

    __tablename__ = "tracked_expiries"
    __table_args__ = (Index("ix_tracked_expiries_expires_on", "expires_on"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("assets.id"))
    document_type: Mapped[str] = mapped_column(String(64), default="OTHER", nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    expires_on: Mapped[date] = mapped_column(Date, nullable=False)
    reminder_days_before: Mapped[int] = mapped_column(Integer, default=90, nullable=False)
    status: Mapped[ExpiryStatus] = mapped_column(
        Enum(ExpiryStatus), default=ExpiryStatus.ACTIVE, nullable=False
    )
    extracted_snippet: Mapped[str | None] = mapped_column(Text)
    verified_by_user: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
