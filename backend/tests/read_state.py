"""Give a test's file the reading that the app's own reading job would have given it."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from app.services.read_result import READER_VERSION, keep_read_result
from app.services.readers import supported
from app.services.readers.items import Limits
from app.services.readers.process import read_whole

# For a stand-in file object that was read in full and held nothing private.
READ_CLEAN: dict[str, Any] = {
    "sha256": "a" * 64,
    "read_sha256": "a" * 64,
    "reader_version": READER_VERSION,
    "private_found": False,
    "read_complete": True,
    "read_text_complete": True,
    "read_skipped": [],
}


def mark_read(asset: Any) -> None:
    """Read the real file of a row that a test made directly, without the reading job."""
    path = Path(asset.full_path)
    if not path.is_file() or not supported(path):
        return
    asset.sha256 = asset.sha256 or hashlib.sha256(path.read_bytes()).hexdigest()
    result = read_whole(path, Limits())
    assert result is not None
    keep_read_result(asset, result, result.sha256)
