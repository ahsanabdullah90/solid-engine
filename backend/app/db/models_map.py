"""Maps of where files live on other computers (services/file_map_import.py).

Kept apart from assets on purpose: an imported row is only ever shown. It takes no part in
search by text, chat, sorting, duplicates, backups or cloud, and is never written into a map
of this computer.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, utcnow


class FileMap(Base):
    __tablename__ = "file_maps"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pc: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    written_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    entries: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class FileMapEntry(Base):
    __tablename__ = "file_map_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    map_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("file_maps.id", ondelete="CASCADE"), index=True
    )
    folder: Mapped[str] = mapped_column(String(200), nullable=False)
    drive: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    drive_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    path: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64))
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    private: Mapped[bool] = mapped_column(Boolean, nullable=False)
