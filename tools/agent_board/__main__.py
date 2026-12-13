"""CLI entrypoint for `python -m tools.agent_board`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import board, config, git_ops


def _parse_areas(raw_areas: list[str]) -> list[str]:
    result: list[str] = []
    for token in raw_areas:
        for part in token.split(","):
            stripped = part.strip()
            if stripped:
                result.append(stripped)
    return result


def _print_list(data: dict) -> None:
    mode = " (offline)" if data.get("offline") else ""
    print(f"=== Agent Board{mode} ===")

    print("\nGreen:")
    if not data["green"]:
        print("  (none)")
    for c in data["green"]:
        print(
            f"  - [{c['agent']}] {c['id']} | {c['branch']} | "
            f"areas: {', '.join(c.get('areas', []))} | state: {c['state']} | {c['task']}"
        )

    print("\nAmber:")
    if not data["amber"]:
        print("  (none)")
    for c in data["amber"]:
        print(
            f"  - [{c['agent']}] {c['id']} | {c['branch']} | "
            f"last beat: {c['heartbeatAt']} | state: {c['state']} | {c['task']}"
        )

    print("\nUnclaimed work (last 24 h):")
    if not data["unclaimed"]:
        print("  (none)")
    for u in data["unclaimed"]:
        print(
            f"  - {u['branch']} ({u['commit']} at {u['committedAt']} by {u['author']}): {u['subject']}"
        )

    print("\nRecent done:")
    if not data["done"]:
        print("  (none)")
    for line in data["done"]:
        print(f"  {line}")

    if data.get("pending"):
        print(f"\nPending offline updates: {len(data['pending'])}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.agent_board",
        description="Solid Engine live multi-agent board CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_claim = sub.add_parser("claim", help="Claim a branch and area prefixes")
    p_claim.add_argument(
        "--agent", required=True, help=f"One of: {', '.join(config.ALLOWED_AGENTS)}"
    )
    p_claim.add_argument("--task", required=True, help="Short description of work")
    p_claim.add_argument(
        "--areas",
        nargs="+",
        required=True,
        help="Path prefixes (space or comma separated)",
    )
    p_claim.add_argument(
        "--branch", default=None, help="Branch name (defaults to current branch)"
    )
    p_claim.add_argument("--agent-name", default="", help="Session or thread name")
    p_claim.add_argument("--worktree", default="", help="Worktree path if applicable")
    p_claim.add_argument("--link", default="", help="Thread, PR, or issue URL")

    p_beat = sub.add_parser("beat", help="Refresh heartbeat for an active claim")
    p_beat.add_argument(
        "--id",
        dest="claim_id",
        default=None,
        help="Claim ID (defaults to current branch)",
    )
    p_beat.add_argument("--branch", default=None, help="Branch name")
    p_beat.add_argument("--state", choices=["working", "waiting"], default=None)
    p_beat.add_argument(
        "--force", action="store_true", help="Bypass 45-minute push throttle"
    )
    p_beat.add_argument(
        "--from-hook",
        action="store_true",
        help="Internal flag used by post-commit hook",
    )

    p_release = sub.add_parser("release", help="Release an active claim")
    p_release.add_argument("--id", dest="claim_id", default=None, help="Claim ID")
    p_release.add_argument("--branch", default=None, help="Branch name")
    p_release.add_argument("--reason", default=None, help="Optional release note")

    p_takeover = sub.add_parser("takeover", help="Take over an amber claim")
    p_takeover.add_argument(
        "--id", dest="claim_id", required=True, help="Amber claim ID to take over"
    )
    p_takeover.add_argument("--reason", required=True, help="Why you are taking over")
    p_takeover.add_argument(
        "--agent", default="Human", help=f"One of: {', '.join(config.ALLOWED_AGENTS)}"
    )
    p_takeover.add_argument("--task", default=None, help="Override task description")
    p_takeover.add_argument(
        "--areas", nargs="+", default=None, help="Override area prefixes"
    )
    p_takeover.add_argument("--agent-name", default="", help="Session or thread name")
    p_takeover.add_argument("--worktree", default=None, help="Worktree path")
    p_takeover.add_argument("--link", default="", help="Thread, PR, or issue URL")

    p_list = sub.add_parser("list", help="Show green, amber, done, and unclaimed work")
    p_list.add_argument(
        "--offline", action="store_true", help="Read from last fetched board ref"
    )

    p_sweep = sub.add_parser(
        "sweep", help="Release merged claims and list unclaimed branches"
    )
    p_sweep.add_argument("--dry-run", action="store_true", help="Do not push releases")
    p_sweep.add_argument(
        "--offline", action="store_true", help="Do not fetch from remote"
    )

    sub.add_parser(
        "check-commit", help="Hook check: verify current branch has an active claim"
    )
    sub.add_parser(
        "install-hooks", help="Enable .githooks via git config core.hooksPath"
    )

    return parser


def main(argv: list[str] | None = None, cwd: Path | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    work_dir = (cwd or Path.cwd()).resolve()

    try:
        if args.command == "claim":
            claim = board.cmd_claim(
                work_dir,
                agent=args.agent,
                task=args.task,
                areas=_parse_areas(args.areas),
                branch=args.branch,
                agent_name=args.agent_name,
                worktree=args.worktree,
                link=args.link,
            )
            print(
                f"Claimed {claim['id']} on '{claim['branch']}' ({', '.join(claim['areas'])})"
            )
            return 0

        if args.command == "beat":
            res = board.cmd_beat(
                work_dir,
                claim_id=args.claim_id,
                branch=args.branch,
                state=args.state,
                force=args.force,
                from_hook=args.from_hook,
            )
            if not args.from_hook:
                print(f"Beat: {res['status']}")
            return 0

        if args.command == "release":
            res = board.cmd_release(
                work_dir,
                claim_id=args.claim_id,
                branch=args.branch,
                reason=args.reason,
            )
            if res["status"] == "queued":
                print("Offline: release queued in .git/agent-board-pending.json")
            else:
                print(f"Released {res['claim']['id']}")
            return 0

        if args.command == "takeover":
            claim = board.cmd_takeover(
                work_dir,
                claim_id=args.claim_id,
                reason=args.reason,
                agent=args.agent,
                task=args.task,
                areas=_parse_areas(args.areas) if args.areas else None,
                agent_name=args.agent_name,
                worktree=args.worktree,
                link=args.link,
            )
            print(f"Took over {claim['takenOverFrom']} -> {claim['id']}")
            return 0

        if args.command == "list":
            data = board.cmd_list(work_dir, offline=args.offline)
            _print_list(data)
            return 0

        if args.command == "sweep":
            res = board.cmd_sweep(work_dir, dry_run=args.dry_run, offline=args.offline)
            print(
                f"Sweep: released {len(res['released'])} merged claim(s); {len(res['unclaimed'])} unclaimed branch(es)."
            )
            for c in res["released"]:
                print(f"  released: {c['id']} ({c['branch']})")
            for u in res["unclaimed"]:
                print(f"  unclaimed: {u['branch']} ({u['commit']}): {u['subject']}")
            return 0

        if args.command == "check-commit":
            ok, msg = board.cmd_check_commit(work_dir)
            if not ok:
                print(msg, file=sys.stderr)
                return 1
            return 0

        if args.command == "install-hooks":
            hooks_dir = board.cmd_install_hooks(work_dir)
            print(f"Configured core.hooksPath -> {hooks_dir}")
            return 0

    except (board.BoardError, git_ops.GitError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
