from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.session import get_db
from app.services import folder_picker
from app.services.asset_files import (
    MAX_TEXT_PREVIEW_BYTES,
    TEXT_PREVIEW_EXTS,
    load_verified_asset_path,
)
from app.services.extractors import IMAGE_EXTENSIONS, stored_thumbnail

router = APIRouter(prefix="/api", tags=["preview-and-diff"])

# The type an image is sent as: chosen here, not by the computer's own table.
IMAGE_TYPES = {
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
}
INLINE_IMAGE_EXTS = IMAGE_EXTENSIONS | {".gif", ".svg"}
# What is sent is a file of the owner's, never a page of the app's: the browser must not guess
# another type, and an image opened by itself may run nothing.
PLAIN = {"X-Content-Type-Options": "nosniff"}
PICTURE = {
    **PLAIN,
    "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:",
}


@router.get("/assets/{asset_id}/preview")
async def preview_asset(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Securely stream an image, PDF, or text file inline for the Control Center preview modal."""
    asset, fpath = await load_verified_asset_path(db, asset_id)
    ext = fpath.suffix.lower()

    if ext in TEXT_PREVIEW_EXTS:
        with fpath.open("rb") as f:
            raw = f.read(MAX_TEXT_PREVIEW_BYTES)
        return PlainTextResponse(raw.decode("utf-8", errors="replace"), headers=PLAIN)

    if ext == ".pdf":
        # No sandbox here: it would stop the browser's own PDF viewer.
        return FileResponse(
            path=str(fpath),
            media_type="application/pdf",
            filename=asset.filename,
            content_disposition_type="inline",
            headers=PLAIN,
        )

    if ext in INLINE_IMAGE_EXTS:
        return FileResponse(path=str(fpath), media_type=IMAGE_TYPES[ext], headers=PICTURE)

    # Fallback: return extracted text preview if available (e.g., .docx)
    if asset.extracted_text_preview:
        return PlainTextResponse(asset.extracted_text_preview, headers=PLAIN)
    raise HTTPException(
        status_code=415, detail=f"Inline preview not supported for {ext or 'binary'} files."
    )


class Shown(Answer):
    shown: bool


@router.post("/assets/{asset_id}/show-in-folder", response_model=Shown)
async def show_asset_in_folder(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Open the file's folder with the file selected. Takes an id only and never runs the file."""
    asset, _checked = await load_verified_asset_path(db, asset_id)
    try:
        # The plain path: Explorer does not read the long form used to open files.
        await asyncio.to_thread(folder_picker.show_in_folder, Path(asset.full_path))
    except folder_picker.CannotShow as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"shown": True}


@router.get("/assets/{asset_id}/thumbnail")
async def get_asset_thumbnail(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Serve cached PNG thumbnail for fast gallery rendering."""
    asset, fpath = await load_verified_asset_path(db, asset_id)
    if thumbnail := stored_thumbnail(asset.thumbnail_path):
        return FileResponse(path=thumbnail, media_type="image/png", headers=PICTURE)
    ext = fpath.suffix.lower()
    if ext in INLINE_IMAGE_EXTS:
        return FileResponse(path=str(fpath), media_type=IMAGE_TYPES[ext], headers=PICTURE)
    raise HTTPException(status_code=404, detail="No thumbnail available for this asset.")
