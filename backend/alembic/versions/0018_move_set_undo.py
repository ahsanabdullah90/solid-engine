"""Keep what undoing a list did to each line, and mark private targets

Revision ID: 0018_move_set_undo
Revises: 0017_move_set_answer
Create Date: 2026-12-29 07:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0018_move_set_undo"
down_revision: str | None = "0017_move_set_answer"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "move_set_lines",
        sa.Column("target_private", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.alter_column("move_set_lines", "target_private", server_default=None)
    op.add_column("move_set_lines", sa.Column("undo_result", sa.String(20), nullable=True))
    op.add_column("move_set_lines", sa.Column("undo_detail", sa.Text(), nullable=True))


def downgrade() -> None:
    for column in ("undo_detail", "undo_result", "target_private"):
        op.drop_column("move_set_lines", column)
