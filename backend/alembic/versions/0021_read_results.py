"""What a whole reading of each file found

Revision ID: 0021_read_results
Revises: 0020_activity_events
Create Date: 2026-12-29 14:15:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0021_read_results"
down_revision: str | None = "0020_activity_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("private_found", sa.Boolean()),
    ("read_complete", sa.Boolean()),
    ("read_text_complete", sa.Boolean()),
    ("read_skipped", postgresql.JSONB(none_as_null=True)),
    ("reader_version", sa.String(16)),
    ("read_sha256", sa.String(64)),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column("assets", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("assets", name)
