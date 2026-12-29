"""initial schema (all core + optional module tables)

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-11

Generated from Base.metadata at the Sequence 06 baseline (17 tables).
Enum types are created once up front because several tables share them.
"""

from __future__ import annotations

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    bind = op.get_bind()
    postgresql.ENUM(
        "NEW",
        "INDEXED",
        "LINKED",
        "INBOX",
        "QUARANTINED",
        "MISSING",
        "ARCHIVED",
        "ERROR",
        name="assetstatus",
    ).create(bind, checkfirst=True)
    postgresql.ENUM("GOOGLE_DRIVE", "RCLONE_REMOTE", name="cloud_provider_enum").create(
        bind, checkfirst=True
    )
    postgresql.ENUM(
        "SYNCED_VERIFIED",
        "NEEDS_UPLOAD",
        "NEEDS_CLOUD_UPDATE",
        "REMOTE_ONLY",
        "CONFLICT",
        "LOCAL_OFFLOADED",
        name="cloud_sync_state_enum",
    ).create(bind, checkfirst=True)
    postgresql.ENUM("OPEN", "RESOLVED", "IGNORED", name="duplicategroupstatus").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("EXACT", "NEAR_TEXT", "NEAR_IMAGE", name="duplicatematchtype").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("ACTIVE", "RENEWED", "DISMISSED", name="expirystatus").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("WARNING", "ERROR", "CRITICAL", name="incidentseverity").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("RULE", "LOCAL_GPU", "DEEPSEEK", "CLAUDE", "USER", name="linksource").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("PROJECT", "CATEGORY", name="linktargettype").create(bind, checkfirst=True)
    postgresql.ENUM("ACTIVE", "PAUSED", "ARCHIVED", name="projectstatus").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("LINK", "MOVE", "QUARANTINE", "RENAME", name="proposalactiontype").create(
        bind, checkfirst=True
    )
    postgresql.ENUM(
        "PROPOSED", "APPROVED", "REJECTED", "EXECUTED", "FAILED", name="proposalstatus"
    ).create(bind, checkfirst=True)
    postgresql.ENUM("AES_256_GCM", "AGE_CLI", name="vault_backend_enum").create(
        bind, checkfirst=True
    )
    postgresql.ENUM("SEALED", "RESTORED", "ERROR", name="vault_item_status_enum").create(
        bind, checkfirst=True
    )
    op.create_table(
        "api_usage_logs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_usage_created_at", "api_usage_logs", ["created_at"], unique=False)
    op.create_table(
        "categories",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_sensitive", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["categories.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("parent_id", "name", name="uq_category_parent_name"),
    )
    op.create_table(
        "cloud_remote_items",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "provider",
            postgresql.ENUM(
                "GOOGLE_DRIVE", "RCLONE_REMOTE", name="cloud_provider_enum", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("remote_name", sa.String(length=255), nullable=False),
        sa.Column("remote_file_id", sa.String(length=512), nullable=True),
        sa.Column("remote_path", sa.String(length=2048), nullable=False),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("md5_checksum", sa.String(length=32), nullable=True),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=True),
        sa.Column("modified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("web_view_link", sa.String(length=2048), nullable=True),
        sa.Column("raw_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_indexed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_cloud_remote_items_md5_checksum"),
        "cloud_remote_items",
        ["md5_checksum"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cloud_remote_items_remote_name"),
        "cloud_remote_items",
        ["remote_name"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cloud_remote_items_sha256_checksum"),
        "cloud_remote_items",
        ["sha256_checksum"],
        unique=False,
    )
    op.create_index(
        "ix_cloud_remote_name_path",
        "cloud_remote_items",
        ["remote_name", "remote_path"],
        unique=False,
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=200), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "ACTIVE", "PAUSED", "ARCHIVED", name="projectstatus", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("canonical_folder", sa.Text(), nullable=True),
        sa.Column("keywords", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("centroid_embedding", pgvector.sqlalchemy.vector.VECTOR(dim=1024), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
        sa.UniqueConstraint("slug"),
    )
    op.create_table(
        "smart_rules",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("path_prefix", sa.Text(), nullable=True),
        sa.Column("filename_glob", sa.String(length=256), nullable=True),
        sa.Column("ext", sa.String(length=32), nullable=True),
        sa.Column("keyword_any", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "target_type",
            postgresql.ENUM("PROJECT", "CATEGORY", name="linktargettype", create_type=False),
            nullable=False,
        ),
        sa.Column("target_id", sa.UUID(), nullable=False),
        sa.Column("auto_move_folder", sa.Text(), nullable=True),
        sa.Column("hit_count", sa.Integer(), nullable=False),
        sa.Column("created_from_feedback", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "system_incidents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("service", sa.String(length=50), nullable=False),
        sa.Column(
            "severity",
            postgresql.ENUM(
                "WARNING", "ERROR", "CRITICAL", name="incidentseverity", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=80), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("traceback", sa.Text(), nullable=True),
        sa.Column("context", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_system_incidents_created_at"), "system_incidents", ["created_at"], unique=False
    )
    op.create_index(
        op.f("ix_system_incidents_error_code"), "system_incidents", ["error_code"], unique=False
    )
    op.create_index(
        op.f("ix_system_incidents_service"), "system_incidents", ["service"], unique=False
    )
    op.create_index(
        op.f("ix_system_incidents_severity"), "system_incidents", ["severity"], unique=False
    )
    op.create_table(
        "watched_roots",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("root_path", sa.Text(), nullable=False),
        sa.Column("local_only", sa.Boolean(), nullable=False),
        sa.Column("is_project_container", sa.Boolean(), nullable=False),
        sa.Column("ignore_globs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("use_polling", sa.Boolean(), nullable=False),
        sa.Column("poll_interval_seconds", sa.Integer(), nullable=False),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("root_path"),
    )
    op.create_table(
        "assets",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("root_id", sa.UUID(), nullable=False),
        sa.Column("full_path", sa.Text(), nullable=False),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("ext", sa.String(length=32), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("fast_hash", sa.String(length=64), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("perceptual_hash", sa.String(length=64), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("extracted_text_preview", sa.Text(), nullable=True),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(dim=1024), nullable=True),
        sa.Column("thumbnail_path", sa.Text(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(
                "NEW",
                "INDEXED",
                "LINKED",
                "INBOX",
                "QUARANTINED",
                "MISSING",
                "ARCHIVED",
                "ERROR",
                name="assetstatus",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("file_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("file_modified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["root_id"],
            ["watched_roots.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("full_path"),
    )
    op.create_index(
        "ix_assets_embedding_hnsw",
        "assets",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index("ix_assets_perceptual_hash", "assets", ["perceptual_hash"], unique=False)
    op.create_index("ix_assets_sha256", "assets", ["sha256"], unique=False)
    op.create_index("ix_assets_size_fast_hash", "assets", ["size_bytes", "fast_hash"], unique=False)
    op.create_index("ix_assets_status", "assets", ["status"], unique=False)
    op.create_table(
        "action_proposals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("langgraph_thread_id", sa.String(length=128), nullable=True),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column(
            "action_type",
            postgresql.ENUM(
                "LINK", "MOVE", "QUARANTINE", "RENAME", name="proposalactiontype", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(
                "PROPOSED",
                "APPROVED",
                "REJECTED",
                "EXECUTED",
                "FAILED",
                name="proposalstatus",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_action_proposals_langgraph_thread_id"),
        "action_proposals",
        ["langgraph_thread_id"],
        unique=False,
    )
    op.create_index("ix_proposals_status", "action_proposals", ["status"], unique=False)
    op.create_table(
        "asset_chunks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("heading", sa.String(length=256), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(dim=1024), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("asset_id", "chunk_index", name="uq_asset_chunk_index"),
    )
    op.create_index("ix_asset_chunks_asset_id", "asset_chunks", ["asset_id"], unique=False)
    op.create_index(
        "ix_asset_chunks_embedding_hnsw",
        "asset_chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_table(
        "asset_links",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column(
            "target_type",
            postgresql.ENUM("PROJECT", "CATEGORY", name="linktargettype", create_type=False),
            nullable=False,
        ),
        sa.Column("target_id", sa.UUID(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column(
            "source",
            postgresql.ENUM(
                "RULE",
                "LOCAL_GPU",
                "DEEPSEEK",
                "CLAUDE",
                "USER",
                name="linksource",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("verified_by_user", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("asset_id", "target_type", "target_id", name="uq_asset_target"),
    )
    op.create_index(
        "ix_asset_links_target", "asset_links", ["target_type", "target_id"], unique=False
    )
    op.create_table(
        "cloud_reconciliation_records",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("remote_name", sa.String(length=255), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=True),
        sa.Column("remote_item_id", sa.UUID(), nullable=True),
        sa.Column(
            "state",
            postgresql.ENUM(
                "SYNCED_VERIFIED",
                "NEEDS_UPLOAD",
                "NEEDS_CLOUD_UPDATE",
                "REMOTE_ONLY",
                "CONFLICT",
                "LOCAL_OFFLOADED",
                name="cloud_sync_state_enum",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("local_path", sa.String(length=2048), nullable=True),
        sa.Column("remote_path", sa.String(length=2048), nullable=True),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("local_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("remote_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("local_md5", sa.String(length=32), nullable=True),
        sa.Column("remote_md5", sa.String(length=32), nullable=True),
        sa.Column("local_sha256", sa.String(length=64), nullable=True),
        sa.Column("remote_sha256", sa.String(length=64), nullable=True),
        sa.Column("safe_to_offload", sa.Boolean(), nullable=False),
        sa.Column("offloaded_quarantine_path", sa.String(length=2048), nullable=True),
        sa.Column("reason", sa.String(length=512), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["remote_item_id"], ["cloud_remote_items.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_cloud_recon_remote_state",
        "cloud_reconciliation_records",
        ["remote_name", "state"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cloud_reconciliation_records_asset_id"),
        "cloud_reconciliation_records",
        ["asset_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cloud_reconciliation_records_remote_item_id"),
        "cloud_reconciliation_records",
        ["remote_item_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cloud_reconciliation_records_remote_name"),
        "cloud_reconciliation_records",
        ["remote_name"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cloud_reconciliation_records_state"),
        "cloud_reconciliation_records",
        ["state"],
        unique=False,
    )
    op.create_table(
        "duplicate_groups",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "match_type",
            postgresql.ENUM(
                "EXACT", "NEAR_TEXT", "NEAR_IMAGE", name="duplicatematchtype", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("similarity_score", sa.Float(), nullable=False),
        sa.Column("canonical_asset_id", sa.UUID(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(
                "OPEN", "RESOLVED", "IGNORED", name="duplicategroupstatus", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("diff_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["canonical_asset_id"],
            ["assets.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "tracked_expiries",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=True),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=False),
        sa.Column("reminder_days_before", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "ACTIVE", "RENEWED", "DISMISSED", name="expirystatus", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("extracted_snippet", sa.Text(), nullable=True),
        sa.Column("verified_by_user", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_tracked_expiries_expires_on", "tracked_expiries", ["expires_on"], unique=False
    )
    op.create_table(
        "vault_items",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=True),
        sa.Column("original_path", sa.String(length=2048), nullable=False),
        sa.Column("vault_path", sa.String(length=2048), nullable=False),
        sa.Column("quarantined_original_path", sa.String(length=2048), nullable=True),
        sa.Column("original_filename", sa.String(length=512), nullable=False),
        sa.Column("original_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("encrypted_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("plaintext_sha256", sa.String(length=64), nullable=False),
        sa.Column("ciphertext_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "backend",
            postgresql.ENUM("AES_256_GCM", "AGE_CLI", name="vault_backend_enum", create_type=False),
            nullable=False,
        ),
        sa.Column(
            "status",
            postgresql.ENUM(
                "SEALED", "RESTORED", "ERROR", name="vault_item_status_enum", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("crypto_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sealed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_decrypted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("vault_path"),
    )
    op.create_index(op.f("ix_vault_items_asset_id"), "vault_items", ["asset_id"], unique=False)
    op.create_index(
        op.f("ix_vault_items_plaintext_sha256"), "vault_items", ["plaintext_sha256"], unique=False
    )
    op.create_index(
        "ix_vault_items_status_sealed_at", "vault_items", ["status", "sealed_at"], unique=False
    )
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("proposal_id", sa.UUID(), nullable=True),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=True),
        sa.Column("dest_path", sa.Text(), nullable=True),
        sa.Column("sha256_before", sa.String(length=64), nullable=True),
        sa.Column("sha256_after", sa.String(length=64), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reversible", sa.Boolean(), nullable=False),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["action_proposals.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)
    op.create_table(
        "duplicate_members",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("canonical_score", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["duplicate_groups.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_id", "asset_id", name="uq_dup_group_asset"),
    )


def downgrade() -> None:
    op.drop_table("duplicate_members")
    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_index(op.f("ix_vault_items_asset_id"), table_name="vault_items")
    op.drop_index(op.f("ix_vault_items_plaintext_sha256"), table_name="vault_items")
    op.drop_index("ix_vault_items_status_sealed_at", table_name="vault_items")
    op.drop_table("vault_items")
    op.drop_index("ix_tracked_expiries_expires_on", table_name="tracked_expiries")
    op.drop_table("tracked_expiries")
    op.drop_table("duplicate_groups")
    op.drop_index("ix_cloud_recon_remote_state", table_name="cloud_reconciliation_records")
    op.drop_index(
        op.f("ix_cloud_reconciliation_records_asset_id"), table_name="cloud_reconciliation_records"
    )
    op.drop_index(
        op.f("ix_cloud_reconciliation_records_remote_item_id"),
        table_name="cloud_reconciliation_records",
    )
    op.drop_index(
        op.f("ix_cloud_reconciliation_records_remote_name"),
        table_name="cloud_reconciliation_records",
    )
    op.drop_index(
        op.f("ix_cloud_reconciliation_records_state"), table_name="cloud_reconciliation_records"
    )
    op.drop_table("cloud_reconciliation_records")
    op.drop_index("ix_asset_links_target", table_name="asset_links")
    op.drop_table("asset_links")
    op.drop_index("ix_asset_chunks_asset_id", table_name="asset_chunks")
    op.drop_index(
        "ix_asset_chunks_embedding_hnsw",
        table_name="asset_chunks",
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.drop_table("asset_chunks")
    op.drop_index(op.f("ix_action_proposals_langgraph_thread_id"), table_name="action_proposals")
    op.drop_index("ix_proposals_status", table_name="action_proposals")
    op.drop_table("action_proposals")
    op.drop_index(
        "ix_assets_embedding_hnsw",
        table_name="assets",
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.drop_index("ix_assets_perceptual_hash", table_name="assets")
    op.drop_index("ix_assets_sha256", table_name="assets")
    op.drop_index("ix_assets_size_fast_hash", table_name="assets")
    op.drop_index("ix_assets_status", table_name="assets")
    op.drop_table("assets")
    op.drop_table("watched_roots")
    op.drop_index(op.f("ix_system_incidents_created_at"), table_name="system_incidents")
    op.drop_index(op.f("ix_system_incidents_error_code"), table_name="system_incidents")
    op.drop_index(op.f("ix_system_incidents_service"), table_name="system_incidents")
    op.drop_index(op.f("ix_system_incidents_severity"), table_name="system_incidents")
    op.drop_table("system_incidents")
    op.drop_table("smart_rules")
    op.drop_table("projects")
    op.drop_index(op.f("ix_cloud_remote_items_md5_checksum"), table_name="cloud_remote_items")
    op.drop_index(op.f("ix_cloud_remote_items_remote_name"), table_name="cloud_remote_items")
    op.drop_index(op.f("ix_cloud_remote_items_sha256_checksum"), table_name="cloud_remote_items")
    op.drop_index("ix_cloud_remote_name_path", table_name="cloud_remote_items")
    op.drop_table("cloud_remote_items")
    op.drop_table("categories")
    op.drop_index("ix_api_usage_created_at", table_name="api_usage_logs")
    op.drop_table("api_usage_logs")
    bind = op.get_bind()
    postgresql.ENUM(name="assetstatus").drop(bind, checkfirst=True)
    postgresql.ENUM(name="cloud_provider_enum").drop(bind, checkfirst=True)
    postgresql.ENUM(name="cloud_sync_state_enum").drop(bind, checkfirst=True)
    postgresql.ENUM(name="duplicategroupstatus").drop(bind, checkfirst=True)
    postgresql.ENUM(name="duplicatematchtype").drop(bind, checkfirst=True)
    postgresql.ENUM(name="expirystatus").drop(bind, checkfirst=True)
    postgresql.ENUM(name="incidentseverity").drop(bind, checkfirst=True)
    postgresql.ENUM(name="linksource").drop(bind, checkfirst=True)
    postgresql.ENUM(name="linktargettype").drop(bind, checkfirst=True)
    postgresql.ENUM(name="projectstatus").drop(bind, checkfirst=True)
    postgresql.ENUM(name="proposalactiontype").drop(bind, checkfirst=True)
    postgresql.ENUM(name="proposalstatus").drop(bind, checkfirst=True)
    postgresql.ENUM(name="vault_backend_enum").drop(bind, checkfirst=True)
    postgresql.ENUM(name="vault_item_status_enum").drop(bind, checkfirst=True)
