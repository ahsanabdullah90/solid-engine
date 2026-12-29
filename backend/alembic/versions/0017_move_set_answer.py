"""Keep the answer to a list of moves and what became of each line

Revision ID: 0017_move_set_answer
Revises: 0016_move_sets
Create Date: 2026-12-29 06:10:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0017_move_set_answer"
down_revision: str | None = "0016_move_sets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("move_sets", sa.Column("detail", sa.Text(), nullable=True))
    op.add_column(
        "move_set_lines",
        sa.Column("ticked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.alter_column("move_set_lines", "ticked", server_default=None)
    op.add_column("move_set_lines", sa.Column("result", sa.String(20), nullable=True))
    op.add_column("move_set_lines", sa.Column("detail", sa.Text(), nullable=True))


def downgrade() -> None:
    for column in ("detail", "result", "ticked"):
        op.drop_column("move_set_lines", column)
    op.drop_column("move_sets", "detail")
