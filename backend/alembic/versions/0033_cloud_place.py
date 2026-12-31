"""A moved computer's folders get a cloud place of their own

Revision ID: 0033_cloud_place
Revises: 0032_uploads_elsewhere
Create Date: 2026-12-31 06:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0033_cloud_place"
down_revision: str | None = "0032_uploads_elsewhere"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("watched_roots", sa.Column("cloud_place", sa.String(8)))
    # A database loaded before this: the folders that came with it, not those added since.
    op.execute(
        """
        UPDATE watched_roots
        SET cloud_place = left(replace(gen_random_uuid()::text, '-', ''), 8)
        WHERE created_at < (
            SELECT max(created_at) FROM audit_logs
            WHERE action_type = 'LOADED_ON_NEW_COMPUTER'
        )
        """
    )


def downgrade() -> None:
    op.drop_column("watched_roots", "cloud_place")
