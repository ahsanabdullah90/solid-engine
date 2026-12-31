"""Which disk a watched folder is on

Revision ID: 0030_drive_identity
Revises: 0029_project_limits
Create Date: 2026-12-30 23:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0030_drive_identity"
down_revision: str | None = "0029_project_limits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("watched_roots", sa.Column("drive_label", sa.String(255)))
    op.add_column("watched_roots", sa.Column("drive_serial", sa.String(16)))
    op.add_column("storage_volumes", sa.Column("serial", sa.String(16)))


def downgrade() -> None:
    op.drop_column("storage_volumes", "serial")
    op.drop_column("watched_roots", "drive_serial")
    op.drop_column("watched_roots", "drive_label")
