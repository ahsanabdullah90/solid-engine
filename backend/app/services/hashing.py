from __future__ import annotations

import fnmatch
import hashlib
import mimetypes
import os
from pathlib import Path

try:
    import imagehash
    from PIL import Image
except ImportError:  # pragma: no cover - optional in minimal environments
    imagehash = None
    Image = None

FAST_HASH_CHUNK = 64 * 1024  # 64 KB head + 64 KB tail
SHA256_CHUNK = 1024 * 1024  # 1 MB streaming chunks
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
PROJECT_MARKERS = {".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod", "pom.xml"}


LONG_PATH_PREFIX = "\\\\?\\"
# Windows refuses folders from 248 and files from 260 characters; temporary names need a little room.
LONG_PATH_FROM = 235


def windows_long_form(absolute: str) -> str:
    """`\\\\?\\` form of an absolute Windows path (drive or network share)."""
    if absolute.startswith((LONG_PATH_PREFIX, "\\\\.\\")):
        return absolute
    if absolute.startswith("\\\\"):
        return LONG_PATH_PREFIX + "UNC\\" + absolute[2:]
    return LONG_PATH_PREFIX + absolute


def openable_path(path: str | Path, *, always: bool = False) -> Path:
    """The path to hand to file calls. Over about 260 characters Windows needs its long form.

    Only for opening, checking and moving: the database and the owner always see the plain path.
    `always` is for walking a folder, whose subfolders may be long even when it is short.
    """
    if os.name != "nt":
        return Path(path)
    absolute = os.path.abspath(path)  # not resolve(): a link must stay the link
    if always or len(absolute) >= LONG_PATH_FROM:
        return Path(windows_long_form(absolute))
    return Path(path)


WINDOWS_OFFLINE_BITS = 0x1000 | 0x40000 | 0x400000  # OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS
MACOS_DATALESS = 0x40000000  # SF_DATALESS


def is_online_only(st: object) -> bool:
    """True for a cloud placeholder (OneDrive, iCloud, Dropbox...): opening it would download it."""
    attributes = getattr(st, "st_file_attributes", 0) or 0
    flags = getattr(st, "st_flags", 0) or 0
    return bool(attributes & WINDOWS_OFFLINE_BITS) or bool(flags & MACOS_DATALESS)


def compute_fast_hash(file_path: str | Path) -> str | None:
    """Stage-2 fingerprint: hashes file size + first 64KB + last 64KB in milliseconds."""
    path = Path(file_path)
    try:
        size = openable_path(path).stat().st_size
        hasher = hashlib.blake2b(digest_size=16)
        hasher.update(str(size).encode("utf-8"))
        with openable_path(path).open("rb") as f:
            if size <= FAST_HASH_CHUNK * 2:
                hasher.update(f.read())
            else:
                hasher.update(f.read(FAST_HASH_CHUNK))
                f.seek(size - FAST_HASH_CHUNK)
                hasher.update(f.read(FAST_HASH_CHUNK))
        return hasher.hexdigest()
    except OSError:
        return None


def compute_sha256(file_path: str | Path) -> str | None:
    """Stage-3 cryptographic fingerprint streamed in 1MB chunks (safe for multi-GB files)."""
    path = Path(file_path)
    hasher = hashlib.sha256()
    try:
        with openable_path(path).open("rb") as f:
            while chunk := f.read(SHA256_CHUNK):
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return None


def compute_perceptual_hash(file_path: str | Path) -> str | None:
    """Compute 64-bit perceptual hash for supported image files."""
    if imagehash is None or Image is None:
        return None
    path = Path(file_path)
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        return None
    try:
        with Image.open(openable_path(path)) as img:
            return str(imagehash.phash(img))
    except Exception:
        return None


def guess_mime_type(file_path: str | Path) -> str | None:
    mime, _ = mimetypes.guess_type(str(file_path))
    return mime


MANDATORY_IGNORE_GLOBS = (
    ".solid_quarantine",
    ".solid_cache",
    ".solid_logs",
    ".solid_vault",
    ".solid_runtime",
    ".solid_models",
    ".solid_root",
    "*.solid_tmp",
)

# A drive's own bins and service folders. What is moved there counts as gone (MISSING), and a copy
# in one is never counted as a copy that remains. Compared without regard to capitals.
BIN_FOLDER_GLOBS = ("$recycle.bin", "system volume information", ".trash-*", ".trashes")


def in_a_bin(path: str | Path) -> bool:
    return any(
        fnmatch.fnmatchcase(part.casefold(), pattern)
        for part in Path(path).parts
        for pattern in BIN_FOLDER_GLOBS
    )


def should_ignore(path: Path, root_path: Path, ignore_globs: list[str]) -> bool:
    """Return True if any path segment or relative path matches an ignore glob.

    The app's own folders are always ignored, whatever the folder's own list says.
    """
    try:
        rel = path.relative_to(root_path)
    except ValueError:
        rel = path

    parts = rel.parts
    rel_posix = rel.as_posix()
    name = path.name

    if in_a_bin(rel):
        return True
    for pattern in (*ignore_globs, *MANDATORY_IGNORE_GLOBS):
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel_posix, pattern):
            return True
        if any(fnmatch.fnmatch(part, pattern) for part in parts):
            return True
    return False


def is_database_folder(folder: Path) -> bool:
    """A PostgreSQL database (this app's old copy, or any other): PG_VERSION beside base and global."""
    return (
        (folder / "PG_VERSION").is_file()
        and (folder / "base").is_dir()
        and (folder / "global").is_dir()
    )


def in_database_folder(path: Path, root_path: Path) -> bool:
    """True when a file sits in a database folder, at or below the watched folder."""
    for folder in path.parents:
        if is_database_folder(folder):
            return True
        if folder == root_path:
            break
    return False


def is_project_repo_root(dir_path: Path) -> bool:
    """Detect whether a directory is a standalone code repository root."""
    if not dir_path.is_dir():
        return False
    return any((dir_path / marker).exists() for marker in PROJECT_MARKERS)
