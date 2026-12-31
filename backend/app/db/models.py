from __future__ import annotations

import enum
import uuid
from datetime import UTC, date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.db.words import CHUNK_WORDS, NAME_WORDS, QUERY_FUNCTION, WORDS_FUNCTION


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


# --- Enums ---


class AssetStatus(str, enum.Enum):
    NEW = "NEW"
    INDEXED = "INDEXED"
    LINKED = "LINKED"
    INBOX = "INBOX"
    QUARANTINED = "QUARANTINED"
    MISSING = "MISSING"
    ARCHIVED = "ARCHIVED"
    ERROR = "ERROR"


class ProjectStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    ARCHIVED = "ARCHIVED"


class LinkTargetType(str, enum.Enum):
    PROJECT = "PROJECT"
    CATEGORY = "CATEGORY"


class LinkSource(str, enum.Enum):
    RULE = "RULE"
    LOCAL_GPU = "LOCAL_GPU"
    DEEPSEEK = "DEEPSEEK"
    CLAUDE = "CLAUDE"
    USER = "USER"


class DuplicateMatchType(str, enum.Enum):
    EXACT = "EXACT"
    NEAR_TEXT = "NEAR_TEXT"
    NEAR_IMAGE = "NEAR_IMAGE"


class DuplicateGroupStatus(str, enum.Enum):
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"
    IGNORED = "IGNORED"


class ProposalActionType(str, enum.Enum):
    LINK = "LINK"
    MOVE = "MOVE"
    QUARANTINE = "QUARANTINE"
    RENAME = "RENAME"
    CLOUD_SEND = "CLOUD_SEND"


class ProposalStatus(str, enum.Enum):
    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"
    OUT_OF_DATE = "OUT_OF_DATE"
    EXPIRED = "EXPIRED"


# --- Core Tables ---


class WatchedRoot(Base):
    """Top-level directories or drives monitored by Solid Engine."""

    __tablename__ = "watched_roots"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    root_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    local_only: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # A folder new files and scans are dropped into: always private, and everything about a
    # file of it is only ever proposed (services/intake.py).
    is_intake: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    is_project_container: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The disk the folder was last recognised on, written only by a scan that read its marker:
    # one drive letter serves many disks (services/file_map.py).
    drive_label: Mapped[str | None] = mapped_column(String(255))
    drive_serial: Mapped[str | None] = mapped_column(String(16))
    # Its own place in the cloud after a database was loaded here; empty: from the folder's id.
    cloud_place: Mapped[str | None] = mapped_column(String(8))
    ignore_globs: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    use_polling: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    poll_interval_seconds: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    # Workload control: "skip" | "list" | "read" | "full" (services/workload.py), plus
    # per-subfolder overrides keyed by the path relative to root_path ("Old/Taxes": "read").
    processing_level: Mapped[str] = mapped_column(String(8), default="full", nullable=False)
    folder_levels: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict, nullable=False)
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    assets: Mapped[list[Asset]] = relationship(
        "Asset", back_populates="root", cascade="all, delete-orphan"
    )


class Asset(Base):
    """Canonical registry of every tracked file on disk."""

    __tablename__ = "assets"
    __table_args__ = (
        Index("ix_assets_name_words", "name_words", postgresql_using="gin"),
        Index("ix_assets_size_fast_hash", "size_bytes", "fast_hash"),
        Index("ix_assets_sha256", "sha256"),
        Index("ix_assets_perceptual_hash", "perceptual_hash"),
        Index("ix_assets_status", "status"),
        Index("ix_assets_text_source", "text_source"),
        Index("ix_assets_embedding_model", "embedding_model"),
        Index(
            "ix_assets_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    root_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("watched_roots.id"), nullable=False
    )

    full_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    ext: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    # The words of the file name, made by the database (db/words.py). Loaded only when asked for.
    name_words: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed(NAME_WORDS, persisted=True), deferred=True
    )
    mime_type: Mapped[str | None] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    # 3-stage deduplication fingerprints
    fast_hash: Mapped[str | None] = mapped_column(String(64))
    sha256: Mapped[str | None] = mapped_column(String(64))
    perceptual_hash: Mapped[str | None] = mapped_column(String(64))

    # Content & semantic search
    summary: Mapped[str | None] = mapped_column(Text)
    extracted_text_preview: Mapped[str | None] = mapped_column(Text)
    # How the text was obtained: "file", an OCR reader ("docling", "windows_ocr",
    # "tesseract"), "no_text", "ocr_failed", or "waiting_ocr" (read once a reader exists).
    text_source: Mapped[str | None] = mapped_column(String(32))
    # For a picture: the SHA-256 of the file its stored text was read from. NULL when unknown.
    text_sha256: Mapped[str | None] = mapped_column(String(64))
    # A photo's date, camera and place, as it says. Stays on this computer.
    photo_facts: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    # Steps left out for this file while a module was off (see module_state); caught up later.
    skipped_steps: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1024))
    # Which model made `embedding`: vectors of different models are never compared.
    embedding_model: Mapped[str | None] = mapped_column(String(64))
    thumbnail_path: Mapped[str | None] = mapped_column(Text)
    # The work level this file got ("list", "read", "full"); NULL for files from before it.
    work_level: Mapped[str | None] = mapped_column(String(8))

    # What a whole reading of the file found (services/read_result.py). NULL: never read so.
    private_found: Mapped[bool | None] = mapped_column(Boolean)
    read_complete: Mapped[bool | None] = mapped_column(Boolean)  # nothing was left out
    read_text_complete: Mapped[bool | None] = mapped_column(Boolean)  # no text was left out
    read_skipped: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    reader_version: Mapped[str | None] = mapped_column(String(16))
    # The SHA-256 the file had when it was read: a changed file counts as not read.
    read_sha256: Mapped[str | None] = mapped_column(String(64))

    # Zero-loss lifecycle tracking
    status: Mapped[AssetStatus] = mapped_column(
        Enum(AssetStatus), default=AssetStatus.NEW, nullable=False
    )
    file_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    file_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the file was set aside: the only clock for how old it is in quarantine.
    quarantined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The status to give back when a MISSING file returns or is found under a new name.
    status_before_missing: Mapped[AssetStatus | None] = mapped_column(Enum(AssetStatus))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    root: Mapped[WatchedRoot] = relationship("WatchedRoot", back_populates="assets")
    links: Mapped[list[AssetLink]] = relationship(
        "AssetLink", back_populates="asset", cascade="all, delete-orphan"
    )
    proposals: Mapped[list[ActionProposal]] = relationship(
        "ActionProposal", back_populates="asset", cascade="all, delete-orphan"
    )
    chunks: Mapped[list[AssetChunk]] = relationship(
        "AssetChunk", back_populates="asset", cascade="all, delete-orphan"
    )


class AssetChunk(Base):
    """Page- and heading-anchored document chunks for granular RAG retrieval."""

    __tablename__ = "asset_chunks"
    __table_args__ = (
        UniqueConstraint("asset_id", "chunk_index", name="uq_asset_chunk_index"),
        Index("ix_asset_chunks_asset_id", "asset_id"),
        Index("ix_asset_chunks_words", "words", postgresql_using="gin"),
        Index(
            "ix_asset_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    heading: Mapped[str | None] = mapped_column(String(256), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    words: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed(CHUNK_WORDS, persisted=True), deferred=True
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1024))
    embedding_model: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    asset: Mapped[Asset] = relationship("Asset", back_populates="chunks")


class Project(Base):
    """User projects that files and folders connect to."""

    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint("auto_limit BETWEEN 0.85 AND 1.0", name="ck_projects_auto_limit"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    status: Mapped[ProjectStatus] = mapped_column(
        Enum(ProjectStatus), default=ProjectStatus.ACTIVE, nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text)
    canonical_folder: Mapped[str | None] = mapped_column(Text)
    # What files filed here would be called, and in which folders (services/naming.py).
    folder_template: Mapped[str | None] = mapped_column(Text)
    name_template: Mapped[str | None] = mapped_column(Text)
    # From how sure a cloud AI must be for a file to be filed here without asking. Empty: the
    # general limit. `declined`: how many answers were judged when a proposal was turned down.
    auto_limit: Mapped[float | None] = mapped_column(Float)
    auto_limit_declined: Mapped[int | None] = mapped_column(Integer)
    keywords: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    centroid_embedding: Mapped[list[float] | None] = mapped_column(Vector(1024))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class Category(Base):
    """Hierarchical Personal categories (e.g., Personal -> Finance -> Tax)."""

    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("parent_id", "name", name="uq_category_parent_name"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("categories.id")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    parent: Mapped[Category | None] = relationship("Category", remote_side=[id])


class AssetLink(Base):
    """Many-to-many connection from an Asset to a Project or Personal Category."""

    __tablename__ = "asset_links"
    __table_args__ = (
        UniqueConstraint("asset_id", "target_type", "target_id", name="uq_asset_target"),
        Index("ix_asset_links_target", "target_type", "target_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id"), nullable=False
    )
    target_type: Mapped[LinkTargetType] = mapped_column(Enum(LinkTargetType), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text)
    source: Mapped[LinkSource] = mapped_column(
        Enum(LinkSource), default=LinkSource.USER, nullable=False
    )
    verified_by_user: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    asset: Mapped[Asset] = relationship("Asset", back_populates="links")


class Suggestion(Base):
    """One thing sorting suggested for a file, however sure, and what the owner made of it."""

    __tablename__ = "suggestions"
    __table_args__ = (Index("ix_suggestions_asset", "asset_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), nullable=False
    )
    file_sha256: Mapped[str | None] = mapped_column(String(64))  # the content it was about
    target_type: Mapped[LinkTargetType] = mapped_column(Enum(LinkTargetType), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(20), nullable=False)  # rule, deepseek, claude...
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("smart_rules.id", ondelete="SET NULL")
    )  # which rule said so, while it is there
    outcome: Mapped[str | None] = mapped_column(String(20))  # None until the owner decides
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MoveSet(Base):
    """A list of waiting moves shown to the owner, to be approved together."""

    __tablename__ = "move_sets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # OPEN until answered, then RUNNING, then DONE, REFUSED (nothing moved) or STOPPED.
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)  # why it was refused or stopped
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)  # of the lines as shown
    waiting: Mapped[int] = mapped_column(Integer, nullable=False)  # moves waiting then
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    lines: Mapped[list[MoveSetLine]] = relationship(
        order_by="MoveSetLine.position", lazy="selectin", cascade="all, delete-orphan"
    )


class MoveSetLine(Base):
    """One move in a list, as it was shown. Paths stay in this database."""

    __tablename__ = "move_set_lines"
    __table_args__ = (Index("ix_move_set_lines_set", "set_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    set_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("move_sets.id", ondelete="CASCADE"), nullable=False
    )
    proposal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("action_proposals.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    destination: Mapped[str] = mapped_column(Text, nullable=False)
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    # What approving the move also files the file under.
    target_type: Mapped[str | None] = mapped_column(String(20))
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_name: Mapped[str | None] = mapped_column(Text)
    target_private: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    note: Mapped[str | None] = mapped_column(String(40))  # why it cannot be ticked
    ticked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # MOVED, CHANGED, FAILED, NOT_STARTED or UNCHECKED, once answered.
    result: Mapped[str | None] = mapped_column(String(20))
    detail: Mapped[str | None] = mapped_column(Text)
    # UNDONE or LEFT (why is in `undo_detail`), once an undo of the list reached this line.
    undo_result: Mapped[str | None] = mapped_column(String(20))
    undo_detail: Mapped[str | None] = mapped_column(Text)


class DuplicateGroup(Base):
    """Cluster of exact or near-duplicate files awaiting resolution."""

    __tablename__ = "duplicate_groups"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_type: Mapped[DuplicateMatchType] = mapped_column(Enum(DuplicateMatchType), nullable=False)
    similarity_score: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    canonical_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id")
    )
    status: Mapped[DuplicateGroupStatus] = mapped_column(
        Enum(DuplicateGroupStatus), default=DuplicateGroupStatus.OPEN, nullable=False
    )
    diff_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    members: Mapped[list[DuplicateMember]] = relationship(
        "DuplicateMember", back_populates="group", cascade="all, delete-orphan"
    )


class DuplicateMember(Base):
    """Individual asset participating in a DuplicateGroup."""

    __tablename__ = "duplicate_members"
    __table_args__ = (UniqueConstraint("group_id", "asset_id", name="uq_dup_group_asset"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("duplicate_groups.id"), nullable=False
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id"), nullable=False
    )
    canonical_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    group: Mapped[DuplicateGroup] = relationship("DuplicateGroup", back_populates="members")


class ActionProposal(Base):
    """Human-in-the-loop proposal tied to a paused LangGraph thread."""

    __tablename__ = "action_proposals"
    __table_args__ = (Index("ix_proposals_status", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    langgraph_thread_id: Mapped[str | None] = mapped_column(String(128), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id"), nullable=False
    )
    action_type: Mapped[ProposalActionType] = mapped_column(
        Enum(ProposalActionType), nullable=False
    )
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[ProposalStatus] = mapped_column(
        Enum(ProposalStatus), default=ProposalStatus.PROPOSED, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    asset: Mapped[Asset] = relationship("Asset", back_populates="proposals")


class AuditLog(Base):
    """Append-only ledger of every file mutation with SHA-256 verification and rollback metadata."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("action_proposals.id")
    )
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_path: Mapped[str | None] = mapped_column(Text)
    dest_path: Mapped[str | None] = mapped_column(Text)
    sha256_before: Mapped[str | None] = mapped_column(String(64))
    sha256_after: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    reversible: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class ApiUsageLog(Base):
    """Tracks DeepSeek and Claude token usage to enforce daily spend caps."""

    __tablename__ = "api_usage_logs"
    __table_args__ = (Index("ix_api_usage_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reserved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SentRecord(Base):
    """One thing that left this PC (`services/sent_log.py`). File names only, never a path."""

    __tablename__ = "sent_records"
    __table_args__ = (Index("ix_sent_records_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    file_names: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)  # started until it is over


class ActivityEvent(Base):
    """One thing that was done (`services/activity.py`). Fixed words and ids only."""

    __tablename__ = "activity_events"
    __table_args__ = (Index("ix_activity_events_at", "at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    actor: Mapped[str] = mapped_column(String(8), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    # The function that did it, from which the page makes its words.
    name: Mapped[str | None] = mapped_column(String(128))
    target_kind: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(8), nullable=False)
    duration_ms: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(String(64))
    # The ledger row of what was changed, if any. No foreign key: the two are cleaned up apart.
    audit_log_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    request_number: Mapped[str | None] = mapped_column(String(64))
    quiet: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class ApiUsageMonthly(Base):
    """Totals per month and model of cloud calls whose single `api_usage_logs` rows were cleaned up."""

    __tablename__ = "api_usage_monthly"

    month: Mapped[date] = mapped_column(Date, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, nullable=False)


# A database made from these models (not by the migrations) needs the word functions first.
for _function in (WORDS_FUNCTION, QUERY_FUNCTION):
    event.listen(Base.metadata, "before_create", DDL(_function.replace("%", "%%")))
