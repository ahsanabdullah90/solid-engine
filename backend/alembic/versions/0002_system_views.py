"""system views: app_settings, storage_volumes, backup_schedules

Revision ID: 0002_system_views
Revises: 0001_initial_schema
Create Date: 2026-12-11 16:51:20.272159
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_system_views"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "backup_schedules",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("FULL_BACKUP", "RESTIC_SNAPSHOT", "RESTIC_CHECK", name="backup_job_kind_enum"),
            nullable=False,
        ),
        sa.Column(
            "cadence",
            sa.Enum("HOURLY", "DAILY", "WEEKLY", name="backup_cadence_enum"),
            nullable=False,
        ),
        sa.Column("hour", sa.Integer(), nullable=False),
        sa.Column("minute", sa.Integer(), nullable=False),
        sa.Column("weekday", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "storage_volumes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("mount_point", sa.Text(), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column(
            "kind", sa.Enum("FIXED", "REMOVABLE", "CLOUD", name="volume_kind_enum"), nullable=False
        ),
        sa.Column("fs_type", sa.String(length=64), nullable=True),
        sa.Column("total_bytes", sa.BigInteger(), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("is_online", sa.Boolean(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_root_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_verify", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mount_point"),
    )


def downgrade() -> None:
    op.drop_table("storage_volumes")
    op.drop_table("backup_schedules")
    op.drop_table("app_settings")
    bind = op.get_bind()
    for name in ("volume_kind_enum", "backup_cadence_enum", "backup_job_kind_enum"):
        postgresql.ENUM(name=name).drop(bind, checkfirst=True)
