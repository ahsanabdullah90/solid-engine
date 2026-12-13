"""Queue audio and video indexed without a transcript, for the transcription job

Revision ID: 0004_queue_transcripts
Revises: 0003_text_source
Create Date: 2026-12-12 16:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_queue_transcripts"
down_revision: str | None = "0003_text_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MEDIA = "('.mp3', '.wav', '.m4a', '.ogg', '.flac', '.mp4', '.mkv', '.mov', '.webm')"


def upgrade() -> None:
    # Data only: files that were never transcribed have no text at all.
    op.execute(
        f"""
        UPDATE assets SET text_source = 'waiting_transcript'
        WHERE lower(ext) IN {MEDIA}
          AND (text_source IS NULL OR text_source = 'file')
          AND coalesce(extracted_text_preview, '') = ''
        """
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE assets SET text_source = NULL "
        f"WHERE text_source = 'waiting_transcript' AND lower(ext) IN {MEDIA}"
    )
