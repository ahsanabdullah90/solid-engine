"""Maps of where files live on other computers

Revision ID: 0031_file_maps
Revises: 0030_drive_identity
Create Date: 2026-12-30 23:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision: str = "0031_file_maps"
down_revision: str | None = "0030_drive_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "file_maps",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("pc", sa.String(64), nullable=False, unique=True),
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entries", sa.Integer(), nullable=False),
    )
    op.create_table(
        "file_map_entries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "map_id",
            UUID(as_uuid=True),
            sa.ForeignKey("file_maps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("folder", sa.String(200), nullable=False),
        sa.Column("drive", sa.String(255), nullable=False),
        sa.Column("drive_seen_at", sa.DateTime(timezone=True)),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64)),
        sa.Column("modified_at", sa.DateTime(timezone=True)),
        sa.Column("missing_since", sa.DateTime(timezone=True)),
        sa.Column("seen_at", sa.DateTime(timezone=True)),
        sa.Column("private", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_file_map_entries_map_id", "file_map_entries", ["map_id"])


def downgrade() -> None:
    op.drop_table("file_map_entries")
    op.drop_table("file_maps")
