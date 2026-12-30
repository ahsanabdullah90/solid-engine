"""Reading a catalogued file safely: the containment check, and a line-by-line comparison."""

from __future__ import annotations

import difflib
import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, WatchedRoot
from app.services.extractors import TEXT_EXTENSIONS
from app.services.hashing import openable_path

TEXT_PREVIEW_EXTS = TEXT_EXTENSIONS
MAX_TEXT_PREVIEW_BYTES = 512 * 1024  # 512 KB cap for safe browser rendering


class FileUnavailable(Exception):
    """Why a catalogued file cannot be read. The API answers with `status` and `detail`."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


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
        "cut": len(diff_lines) > 1500,
    }


async def load_verified_asset_path(db: AsyncSession, asset_id: uuid.UUID) -> tuple[Asset, Path]:
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise FileUnavailable(404, "Asset not found.")
    root = await db.get(WatchedRoot, asset.root_id)
    if not root:
        raise FileUnavailable(403, "Watched root missing for asset.")

    fpath = Path(asset.full_path)
    if not is_within_root(fpath, Path(root.root_path)):
        raise FileUnavailable(403, "Path outside registered watched root.")
    fpath = openable_path(fpath)
    if not fpath.is_file():
        raise FileUnavailable(404, "File no longer exists on disk.")
    return asset, fpath
