"""Uploads made before a database was loaded on this computer are history only

Revision ID: 0032_uploads_elsewhere
Revises: 0031_file_maps
Create Date: 2026-12-31 05:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0032_uploads_elsewhere"
down_revision: str | None = "0031_file_maps"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Safe to run twice, and a row written after the newest load is this computer's own.
    op.execute(
        """
        UPDATE audit_logs
        SET action_type = 'CLOUD_UPLOAD_ELSEWHERE',
            details = coalesce(details, '{}'::jsonb) || '{"was": "CLOUD_UPLOAD_VERIFIED"}'::jsonb
        WHERE action_type = 'CLOUD_UPLOAD_VERIFIED'
          AND created_at < (
              SELECT max(created_at) FROM audit_logs
              WHERE action_type = 'LOADED_ON_NEW_COMPUTER'
          )
        """
    )


def downgrade() -> None:
    """Kept as history: giving the rows back would let another computer's copies be replaced."""
