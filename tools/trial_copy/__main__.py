"""CLI: ``python -m tools.trial_copy --from <folder> --to <trial folder>``.

Shows what it would copy. Add ``--go`` to copy. Your originals are never changed.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .core import TrialCopyError, check_folders, make_plan, run_copy, write_manifest

REPO_ROOT = Path(__file__).resolve().parents[2]
MB = 1024 * 1024


def _human(size: int) -> str:
    if size < 1024:
        return f"{size} byte" if size == 1 else f"{size} bytes"
    value = float(size)
    for unit in ("KB", "MB"):
        value /= 1024
        if value < 1024 and f"{value:.1f}" != "1024.0":
            return f"{value:.1f} {unit}"
    return f"{value / 1024:.1f} GB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.trial_copy",
        description="Copy a sample of real files into a separate trial folder. Originals are never changed.",
    )
    parser.add_argument("--from", dest="source", required=True, help="Folder with your real files")
    parser.add_argument(
        "--to", dest="dest", required=True, help="New trial folder (outside --from)"
    )
    parser.add_argument(
        "--max-files", type=int, default=150, help="Most files to copy (default 150)"
    )
    parser.add_argument(
        "--max-mb", type=int, default=1000, help="Most MB to copy in all (default 1000)"
    )
    parser.add_argument(
        "--max-file-mb",
        type=int,
        default=300,
        help="Skip files bigger than this (default 300)",
    )
    parser.add_argument(
        "--duplicates",
        type=int,
        default=5,
        help="Files to copy twice for the duplicates test (default 5)",
    )
    parser.add_argument("--seed", type=int, default=1, help="Change it to pick a different sample")
    parser.add_argument(
        "--go",
        action="store_true",
        help="Copy for real (without it, only show the plan)",
    )
    args = parser.parse_args(argv)

    try:
        source, dest = check_folders(Path(args.source), Path(args.dest))
        plan = make_plan(
            source,
            max_files=args.max_files,
            max_bytes=args.max_mb * MB,
            max_file_bytes=args.max_file_mb * MB,
            duplicates=args.duplicates,
            seed=args.seed,
        )
    except TrialCopyError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2

    print(f"From: {source}")
    print(f"To:   {dest}")
    kinds = ", ".join(f"{k} {n}" for k, n in sorted(plan.counts.items())) or "none"
    print(f"Files: {len(plan.picked)} ({kinds}), plus {len(plan.duplicates)} copied twice")
    print(f"Size:  {_human(plan.total_bytes)}")
    if not plan.picked:
        print("Nothing to copy.")
        return 1
    if not args.go:
        print("\nThis was only a preview. Add --go to copy.")
        return 0

    try:
        results = run_copy(source, dest, plan)
    except (TrialCopyError, OSError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d-%H%M%S")
    manifest = REPO_ROOT / ".local" / "trial-runs" / f"{stamp}.csv"
    write_manifest(manifest, results)
    print(f"\nCopied and checked {len(results)} files.")
    print(f"List of copies: {manifest}")
    print(
        "Next: add the trial folder under Watched Folders on Command Center (see docs/plans/Updates-Planned.md)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
