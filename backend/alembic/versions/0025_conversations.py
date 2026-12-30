"""Project chats that are kept

Revision ID: 0025_conversations
Revises: 0023_saved_searches
Create Date: 2026-12-30 12:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0025_conversations"
down_revision: str | None = "0023_saved_searches"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    uuid_type = postgresql.UUID(as_uuid=True)
    when = sa.DateTime(timezone=True)
    op.create_table(
        "conversations",
        sa.Column("id", uuid_type, primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("scope_type", sa.String(16)),
        sa.Column("scope_id", uuid_type),
        sa.Column("private", sa.Boolean(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        sa.Column("updated_at", when, nullable=False),
    )
    op.create_table(
        "conversation_turns",
        sa.Column("id", uuid_type, primary_key=True),
        sa.Column(
            "conversation_id",
            uuid_type,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("model_used", sa.String(128), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("citations", postgresql.JSONB(), nullable=False),
        sa.Column("asset_ids", postgresql.JSONB(), nullable=False),
        sa.Column("forgotten", sa.Boolean(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        sa.UniqueConstraint("conversation_id", "position", name="uq_conversation_turn_position"),
    )


def downgrade() -> None:
    op.drop_table("conversation_turns")
    op.drop_table("conversations")
