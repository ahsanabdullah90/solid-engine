from __future__ import annotations

import difflib
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import TextDiff
from app.db.models import Asset, WatchedRoot
from app.db.session import get_db
from app.services.extractors import IMAGE_EXTENSIONS, TEXT_EXTENSIONS
from app.services.hashing import openable_path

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
TEXT_PREVIEW_EXTS = TEXT_EXTENSIONS
MAX_TEXT_PREVIEW_BYTES = 512 * 1024  # 512 KB cap for safe browser rendering


def is_within_root(file_path: Path, root_path: Path) -> bool:
    """Strict path-containment guard: prevents serving files outside a registered WatchedRoot."""
    try:
        file_path.resolve().relative_to(root_path.resolve())
        return True
    except ValueError:
        return False


def compute_unified_diff(
    left_text: str,
    right_text: str,
    *,
    left_label: str = "left",
    right_label: str = "right",
    context_lines: int = 3,
) -> dict:
    """Compute a unified diff summary with line-level additions and removals."""
    left_lines = left_text.splitlines()
    right_lines = right_text.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            left_lines,
            right_lines,
            fromfile=left_label,
            tofile=right_label,
            n=context_lines,
            lineterm="",
        )
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return {
        "left_label": left_label,
        "right_label": right_label,
        "added_lines": added,
        "removed_lines": removed,
        "lines": diff_lines[:1500],  # Cap output size for UI responsiveness
    }


async def _load_verified_asset_path(db: AsyncSession, asset_id: uuid.UUID) -> tuple[Asset, Path]:
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    root = await db.get(WatchedRoot, asset.root_id)
    if not root:
        raise HTTPException(status_code=403, detail="Watched root missing for asset.")

    fpath = Path(asset.full_path)
    if not is_within_root(fpath, Path(root.root_path)):
        raise HTTPException(status_code=403, detail="Path outside registered watched root.")
    fpath = openable_path(fpath)
    if not fpath.is_file():
        raise HTTPException(status_code=404, detail="File no longer exists on disk.")
    return asset, fpath


@router.get("/assets/{asset_id}/preview")
async def preview_asset(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Securely stream an image, PDF, or text file inline for the Control Center preview modal."""
    asset, fpath = await _load_verified_asset_path(db, asset_id)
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


@router.get("/assets/{asset_id}/thumbnail")
async def get_asset_thumbnail(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Serve cached PNG thumbnail for fast gallery rendering."""
    asset, fpath = await _load_verified_asset_path(db, asset_id)
    if asset.thumbnail_path and Path(asset.thumbnail_path).is_file():
        return FileResponse(path=asset.thumbnail_path, media_type="image/png", headers=PICTURE)
    ext = fpath.suffix.lower()
    if ext in INLINE_IMAGE_EXTS:
        return FileResponse(path=str(fpath), media_type=IMAGE_TYPES[ext], headers=PICTURE)
    raise HTTPException(status_code=404, detail="No thumbnail available for this asset.")


@router.get("/assets/diff", response_model=TextDiff)
async def diff_two_assets(
    left_id: uuid.UUID = Query(...),
    right_id: uuid.UUID = Query(...),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Compute a line-by-line unified diff between two text/code or extracted-document assets."""
    left_asset, left_path = await _load_verified_asset_path(db, left_id)
    right_asset, right_path = await _load_verified_asset_path(db, right_id)

    def _read_comparable_text(asset: Asset, fpath: Path) -> str:
        if fpath.suffix.lower() in TEXT_PREVIEW_EXTS:
            with fpath.open("rb") as f:
                return f.read(MAX_TEXT_PREVIEW_BYTES).decode("utf-8", errors="replace")
        return asset.extracted_text_preview or ""

    left_text = _read_comparable_text(left_asset, left_path)
    right_text = _read_comparable_text(right_asset, right_path)

    return compute_unified_diff(
        left_text,
        right_text,
        left_label=left_asset.filename,
        right_label=right_asset.filename,
    )
