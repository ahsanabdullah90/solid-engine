"""Pick and copy a sample of files for a real-file trial run.

Safety rules:
- The source is only read. Nothing in it is moved, renamed or deleted.
- A file is never overwritten: an existing name gets a ``_1``, ``_2`` ... suffix.
- Every copy is checked with SHA-256 against its source.
- The trial folder must not be inside the source, and the source must not be
  inside the trial folder.
"""

from __future__ import annotations

import csv
import hashlib
import os
import random
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

# Kinds of files, so the sample covers each part of the app.
KINDS: dict[str, frozenset[str]] = {
    "documents": frozenset(
        {
            ".pdf",
            ".doc",
            ".docx",
            ".odt",
            ".rtf",
            ".txt",
            ".md",
            ".xls",
            ".xlsx",
            ".csv",
        }
        | {".ppt", ".pptx"}
    ),
    "images": frozenset(
        {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".heic", ".webp"}
    ),
    "audio": frozenset({".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}),
    "video": frozenset({".mp4", ".mov", ".mkv", ".avi", ".webm"}),
    "code": frozenset(
        {".py", ".js", ".ts", ".tsx", ".json", ".html", ".css", ".ps1", ".sh"}
    ),
}

# Folders that are never sampled: app data, version control, system folders.
SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        ".solid_quarantine",
        ".solid_vault",
        ".solid_runtime",
        ".solid_cache",
        "$RECYCLE.BIN",
        "System Volume Information",
    }
)

CHUNK = 1024 * 1024


class TrialCopyError(Exception):
    """A plain-language reason the copy cannot go ahead."""


@dataclass
class Plan:
    picked: list[Path] = field(default_factory=list)
    duplicates: list[Path] = field(default_factory=list)
    total_bytes: int = 0
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class CopyResult:
    source: Path
    copy: Path
    sha256: str
    size: int
    duplicate: bool


def kind_of(path: Path) -> str:
    ext = path.suffix.lower()
    for kind, exts in KINDS.items():
        if ext in exts:
            return kind
    return "other"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def check_folders(source: Path, dest: Path) -> tuple[Path, Path]:
    """Resolve both folders and refuse unsafe combinations."""
    src = source.expanduser().resolve()
    dst = dest.expanduser().resolve()
    if not src.is_dir():
        raise TrialCopyError(f"The source folder does not exist: {src}")
    if src == dst or _is_within(dst, src):
        raise TrialCopyError(
            "The trial folder is inside the source folder. Pick a trial folder somewhere else, "
            "so the app never watches your originals."
        )
    if _is_within(src, dst):
        raise TrialCopyError(
            "The source folder is inside the trial folder. Pick another trial folder."
        )
    if dst.exists() and not dst.is_dir():
        raise TrialCopyError(f"The trial folder path is a file, not a folder: {dst}")
    return src, dst


def walk_files(source: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
        )
        for name in sorted(filenames):
            if name.startswith((".", "~$")):
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            yield path


def make_plan(
    source: Path,
    *,
    max_files: int,
    max_bytes: int,
    max_file_bytes: int,
    duplicates: int,
    seed: int,
) -> Plan:
    """Pick a spread of files: round-robin across kinds, random within each kind."""
    by_kind: dict[str, list[tuple[Path, int]]] = {}
    for path in walk_files(source):
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size == 0 or size > max_file_bytes:
            continue
        by_kind.setdefault(kind_of(path), []).append((path, size))

    rng = random.Random(seed)
    for files in by_kind.values():
        rng.shuffle(files)

    plan = Plan()
    order = sorted(by_kind)
    while len(plan.picked) < max_files and any(by_kind[k] for k in order):
        for kind in order:
            if len(plan.picked) >= max_files:
                break
            files = by_kind[kind]
            while files:
                path, size = files.pop()
                if plan.total_bytes + size <= max_bytes:
                    plan.picked.append(path)
                    plan.total_bytes += size
                    plan.counts[kind] = plan.counts.get(kind, 0) + 1
                    break

    # A few files are copied twice, so the duplicates screen has something to find.
    for path in plan.picked:
        if len(plan.duplicates) >= duplicates:
            break
        size = path.stat().st_size
        if plan.total_bytes + size <= max_bytes:
            plan.duplicates.append(path)
            plan.total_bytes += size
    return plan


def unique_destination(target: Path) -> Path:
    if not target.exists():
        return target
    for n in range(1, 10_000):
        candidate = target.with_name(f"{target.stem}_{n}{target.suffix}")
        if not candidate.exists():
            return candidate
    raise TrialCopyError(f"Too many files named like {target.name}")


def copy_verified(source_file: Path, target: Path) -> tuple[Path, str]:
    """Copy one file without overwriting and check the copy's SHA-256."""
    before = sha256_of(source_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    final = unique_destination(target)
    tmp = final.with_name(final.name + ".trial_tmp")
    shutil.copy2(source_file, tmp)
    if sha256_of(tmp) != before:
        tmp.unlink()  # our own partial copy, never a user file
        raise TrialCopyError(
            f"The copy of {source_file.name} did not match its source."
        )
    os.replace(tmp, final)
    return final, before


def run_copy(source: Path, dest: Path, plan: Plan) -> list[CopyResult]:
    results: list[CopyResult] = []
    for path in plan.picked:
        rel = path.relative_to(source)
        final, digest = copy_verified(path, dest / rel)
        results.append(CopyResult(path, final, digest, final.stat().st_size, False))
    for path in plan.duplicates:
        rel = path.relative_to(source)
        final, digest = copy_verified(path, dest / "duplicate-check" / rel)
        results.append(CopyResult(path, final, digest, final.stat().st_size, True))
    return results


def write_manifest(manifest: Path, results: list[CopyResult]) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["kind", "duplicate", "size_bytes", "sha256", "copy", "source"])
        for r in results:
            writer.writerow(
                [
                    kind_of(r.source),
                    "yes" if r.duplicate else "",
                    r.size,
                    r.sha256,
                    r.copy,
                    r.source,
                ]
            )
