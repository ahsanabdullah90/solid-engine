from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Integer, String, Text, false
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, LinkTargetType, utcnow


class SmartRule(Base):
    """Deterministic classification rule learned from user approvals or defined manually."""

    __tablename__ = "smart_rules"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Matchers (all non-null matchers must pass)
    path_prefix: Mapped[str | None] = mapped_column(Text)
    filename_glob: Mapped[str | None] = mapped_column(String(256))
    ext: Mapped[str | None] = mapped_column(String(32))
    # Manual rules: any of these in the name or text. Learned rules (created_from_feedback):
    # all of them as whole words in the file name.
    keyword_any: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)

    # Target mapping
    target_type: Mapped[LinkTargetType] = mapped_column(Enum(LinkTargetType), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    auto_move_folder: Mapped[str | None] = mapped_column(Text)

    hit_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_from_feedback: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # A suggested rule the owner deleted is kept, hidden and never used, so it is not made again.
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A suggested rule waits to be run over every file; until then it cannot be switched on.
    check_pending: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    matched_files: Mapped[int | None] = mapped_column(Integer)
    filed_there: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
