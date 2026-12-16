"""CLI: `python -m tools.machine_setup [check|report|list|mark]`.

check   Show which setup steps are done on this computer (nothing leaves the computer).
report  Check, then share the result on the `machine-setup` branch (done / missing only, never values).
list    Show every computer's last shared report.
mark    Confirm a step by hand that cannot be checked right now (e.g. backup-folder when the app is off).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.agent_board import git_ops

from . import checks, store

SYMBOLS = {checks.DONE: "[x]", checks.MISSING: "[ ]", checks.UNKNOWN: "[?]"}


def _print_report(report: dict[str, Any]) -> None:
    when = f" (updated {report['updatedAt']})" if report.get("updatedAt") else ""
    print(f"Computer: {report['machine']}{when}")
    for item in checks.ITEMS:
        result = report.get("items", {}).get(
            item.key, {"state": checks.UNKNOWN, "how": ""}
        )
        state = result.get("state", checks.UNKNOWN)
        how = f" ({result['how']})" if result.get("how") else ""
        line = f"  {SYMBOLS.get(state, '[?]')} {item.title}{how}"
        if state != checks.DONE and item.required:
            line += f"\n        -> {item.hint}"
        print(line)


def summary(report: dict[str, Any]) -> tuple[int, int]:
    """(required steps done, required steps total)."""
    required = [item.key for item in checks.ITEMS if item.required]
    done = sum(
        1
        for key in required
        if report.get("items", {}).get(key, {}).get("state") == checks.DONE
    )
    return done, len(required)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.machine_setup",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="Show this computer's setup steps")
    rep = sub.add_parser(
        "report", help="Check and share the result on the machine-setup branch"
    )
    rep.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be shared, share nothing",
    )
    sub.add_parser("list", help="Show every computer's last shared report")
    mark = sub.add_parser("mark", help="Confirm a step by hand on this computer")
    mark.add_argument("item", choices=checks.ITEM_KEYS)
    mark.add_argument("--undo", action="store_true", help="Remove the confirmation")
    args = parser.parse_args(argv)
    command = args.command or "check"

    try:
        root = git_ops.repo_root(Path.cwd())
    except git_ops.GitError:
        root = Path.cwd()

    try:
        if command == "mark":
            checks.write_mark(root, args.item, not args.undo)
            print(
                f"{'Cleared' if args.undo else 'Confirmed'} '{args.item}' on this computer."
            )
            return 0

        if command == "list":
            try:
                ref = store.fetch(root)
            except git_ops.OfflineError:
                ref = git_ops.resolve_board_ref(root, store.REMOTE, store.BRANCH)
                print("(offline: showing the last copy fetched)")
            reports = store.read_reports(root, ref)
            if not reports:
                print(
                    "No computer has shared a report yet. Run `python -m tools.machine_setup report`."
                )
            for name in sorted(reports):
                _print_report(reports[name])
                done, total = summary(reports[name])
                print(f"  Required steps: {done}/{total}\n")
            return 0

        report = checks.check_machine(root)
        report["schema"] = store.SCHEMA
        if command == "check":
            _print_report(report)
            done, total = summary(report)
            print(
                f"Required steps: {done}/{total}. Share it with `python -m tools.machine_setup report`."
            )
            return 0

        report["updatedAt"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if args.dry_run:
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        _print_report(report)
        sha = store.publish(root, report)
        print(f"Shared on the '{store.BRANCH}' branch ({sha[:7]}).")
        return 0
    except (git_ops.GitError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
