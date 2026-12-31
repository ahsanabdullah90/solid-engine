"""CLI: ``python -m tools.made_up_load run|check --folder <folder> --ledger <file>``.

run    Fill an empty folder with made-up files and keep changing them for a while.
check  Compare the folder with the ledger: 0 all right, 1 something wrong, 2 could not check.
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from . import LoadError, check, run_load


def _left_alone(rel: str, why: str) -> None:
    print(f"Left alone: {rel} ({why})", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.made_up_load",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="Make files and keep changing them")
    check_parser = sub.add_parser("check", help="Compare the folder with the ledger")
    for command in (run_parser, check_parser):
        command.add_argument("--folder", type=Path, required=True, help="Folder of made-up files")
        command.add_argument(
            "--ledger", type=Path, required=True, help="List of changes (outside --folder)"
        )
    run_parser.add_argument("--minutes", type=float, required=True, help="How long to run")
    run_parser.add_argument("--seed", type=int, required=True, help="Picks the changes")
    run_parser.add_argument("--files", type=int, default=200, help="Files to start with (200)")
    run_parser.add_argument(
        "--every", type=float, default=5.0, help="Seconds between changes (default 5)"
    )
    args = parser.parse_args(argv)

    # Urdu names must not stop the program when the output goes to a file.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

    try:
        if args.command == "run":
            load = run_load(
                args.folder,
                args.ledger,
                minutes=args.minutes,
                seed=args.seed,
                files=args.files,
                every=args.every,
                report=_left_alone,
            )
            print(f"Changes made: {load.done}. Files in the ledger: {len(load.state)}.")
            print(f"Left alone: {len(load.left_alone)}")
            return 1 if load.left_alone else 0
        findings = check(args.folder, args.ledger)
    except (LoadError, OSError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2

    print(f"Expected: {findings.expected} files. Found: {findings.found}.")
    for title, paths in (
        ("Missing", findings.missing),
        ("Changed", findings.changed),
        ("Unexpected", findings.unexpected),
    ):
        print(f"{title}: {len(paths)}")
        for path in paths:
            print(f"  {path}")
    return 1 if findings.faults else 0


if __name__ == "__main__":
    sys.exit(main())
