"""Whether what is in a file lets it go to the cloud: read in full and nothing private found.

Used by upload, and before a file filed out of an intake folder may be released from it.
The folder's own rule is checked by the caller.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetChunk, AssetStatus
from app.services.extractors import (
    AUDIO_VIDEO_EXTENSIONS,
    CHECKED_CHUNKS,
    IMAGE_EXTENSIONS,
    TEXT_EXTENSIONS,
    UPLOAD_TEXT_CHARS,
    unread_parts,
    words_outside_text,
)
from app.services.ocr import OCR_READERS, SCAN_CUT, SOURCE_FILE, SOURCE_UNCLEAR
from app.services.privacy import (
    detect_sensitivity,
    is_name_sensitive,
    linked_to_private_category,
    needs_cloud_consent,
)
from app.services.readers.kinds import other_than_named
from app.services.transcription import SOURCE_WHISPER
from app.workers.gpu_service import TRANSCRIPT_CUT

WEB_PAGE_EXTENSIONS = {".html", ".htm"}
# Sound without pictures: a full transcript is the whole content.
SOUND_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}


def _not_read_in_full(asset: Asset, pieces: int, text: str) -> str | None:
    """Why the stored text may not be all of the file, or None.

    The upload sends the whole file, so a file goes only when we can show all of it was read.
    """
    ext, source = asset.ext.lower(), asset.text_source
    if source == SOURCE_UNCLEAR:
        return "the text in it could not be read well enough"
    if ext in WEB_PAGE_EXTENSIONS:  # a word split by tags or a picture in it would be missed
        return "the app cannot read web pages in full yet"
    if ext in TEXT_EXTENSIONS:
        if asset.size_bytes > UPLOAD_TEXT_CHARS:
            return "it is longer than the part that is read"
        read = source == SOURCE_FILE
    elif ext in (".pdf", ".docx"):
        read = source == SOURCE_FILE
    elif ext in IMAGE_EXTENSIONS:
        read = source in OCR_READERS
    elif ext in SOUND_EXTENSIONS:
        read = source == SOURCE_WHISPER
    elif ext in AUDIO_VIDEO_EXTENSIONS:
        return "the pictures in a video were not read"
    else:
        return _why_not_covered(ext)
    if not read:
        return "reading it has not finished, failed, or was not recorded"
    if pieces >= CHECKED_CHUNKS:
        return "it is longer than the part that is kept"
    if asset.size_bytes and not text.strip():
        return "no text was read from it"
    if "\ufffd" in text or "\x00" in text:
        return "some of its text could not be decoded"
    if ext in TEXT_EXTENSIONS and "data:image/" in text.lower():
        return "a picture written into it was not read"
    if SCAN_CUT in text:
        return "only its first part was read"
    if ext in SOUND_EXTENSIONS and TRANSCRIPT_CUT in text:
        return "only its start was transcribed"
    return None


def _why_not_covered(ext: str) -> str:
    if ext in (".xlsx", ".xlsm", ".pptx", ".pptm", ".eml"):
        return "Upload cannot yet check every part of an Excel, PowerPoint or email file"
    if ext == ".zip":
        return "the files inside a ZIP are not read"
    return "the app cannot read this kind of file"


def not_read(reason: str) -> str:
    return f"file was not read in full, so it cannot be checked for private content: {reason}"


def look_into(path: str) -> str | None:
    """Why the file itself may not be sent, or None."""
    if other_than_named(Path(path)):
        return not_read("its content is not what its name says")
    if reason := unread_parts(path):
        return not_read(reason)
    try:
        words = words_outside_text(path)
    except Exception:
        return not_read("its properties could not be checked")
    if is_name_sensitive(words):
        return "its properties, links or hidden fields look private"
    return None


async def content_block_reason(db: AsyncSession, asset: Asset) -> str | None:
    """Why what is in this file keeps it from the cloud, whatever its folder, or None."""
    if asset.status == AssetStatus.NEW or asset.work_level == "list":
        return "file has not been read, so it cannot be checked for private content"
    chunks = (
        await db.execute(
            select(AssetChunk.heading, AssetChunk.content).where(AssetChunk.asset_id == asset.id)
        )
    ).all()
    text = "\n".join(
        [asset.extracted_text_preview or ""]
        + [f"{heading or ''}\n{content}" for heading, content in chunks]
    )
    if asset.private_found or detect_sensitivity(asset.full_path, asset.filename, text, False):
        return "file looks private"
    if await linked_to_private_category(db, asset.id):
        return "file is linked to a private category"
    if await asyncio.to_thread(other_than_named, Path(asset.full_path)):
        return "its content is not what its name says, so it cannot be checked for private content"
    if reason := _not_read_in_full(asset, len(chunks), text):
        return not_read(reason)
    min_chars = settings.cloud_consent_min_text_chars
    unreadable_scan = asset.ext.lower() == ".pdf" and len(text.strip()) < min_chars
    if unreadable_scan or needs_cloud_consent(asset.ext, text, min_chars):
        return "file has too little readable text to check for private content"
    return None
