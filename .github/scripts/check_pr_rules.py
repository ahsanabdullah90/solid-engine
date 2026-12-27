"""Check the repository rules for a pull request (see AGENTS.md section 1, 4-6).

1. Every non-merge commit has a ``Signed-off-by: Name <email>`` trailer.
2. ``STATUS.md`` or ``docs/plans/Updates-Completed.md`` is changed.
3. No unapproved ``.md`` files are added outside the allowlist in ``AGENTS.md`` section 1.
4. Nothing tied to one computer is added: no machine-only files, and no absolute
   home-folder paths in added lines (tests may use made-up paths).

Run it locally before opening a pull request (Windows or Linux, Python 3.11+):

    python .github/scripts/check_pr_rules.py --base origin/main

Exit code 0 means every rule passes.
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys

SIGNOFF = re.compile(r"^Signed-off-by: \S.* <[^<>\s]+@[^<>\s]+>\s*$", re.MULTILINE)

# Files that must stay on one computer (also listed in .gitignore).
MACHINE_FILES = [
    ".env",
    ".env.*",
    "*/.env",
    ".local/*",
    "*.local.*",
    ".claude/settings.local.json",
    ".vscode/settings.json",
    ".idea/*",
    "*.code-workspace",
    "gdrive_token.json",
    "*.dump",
]
ALLOWED_MACHINE_FILES = [".env.example", "*.example.*"]

# Approved markdown locations (AGENTS.md section 1). New .md files outside this list are blocked.
ALLOWED_MD_FILES = [
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "STATUS.md",
    "docs/SETUP.md",
    "docs/ARCHITECTURE.md",
    "docs/ENGINEERING.md",
    "docs/plans/Updates-Planned.md",
    "docs/plans/Updates-Completed.md",
    "docs/templates/*.example.md",
    "docs/adr/*.md",
    "tools/*/README.md",
    ".github/*.md",
    ".claude/agents/*.md",
]

# Absolute paths into a person's home folder, e.g. C:\Users\<name> or /home/<name>/.
HOME_PATH = re.compile(
    r"(?i)\b[A-Z]:[\\/]+Users[\\/]+(?!me\b|user\b|username\b|<|\.\.\.)[^\\/\s\"'`]+"
    r"|(?<![\w.])/(?:home|Users)/(?!user\b|me\b|username\b|runner\b|<)[A-Za-z0-9._-]+/"
)
# Folders where made-up example paths are fine.
PATH_CHECK_SKIP = ["backend/tests/*", "frontend/src/__tests__/*", "*.test.ts", "*.test.tsx"]


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def check_signoff(rng: str) -> list[str]:
    errors = []
    for sha in git("rev-list", "--no-merges", rng).split():
        message = git("log", "-1", "--format=%B", sha)
        if not SIGNOFF.search(message):
            subject = message.splitlines()[0] if message else ""
            errors.append(
                f"commit {sha[:10]} ({subject!r}) has no 'Signed-off-by: Name <email>' line"
            )
    return errors


def check_status(rng: str) -> list[str]:
    changed = git("diff", "--name-only", rng.replace("..", "...", 1)).split()
    if "STATUS.md" not in changed and "docs/plans/Updates-Completed.md" not in changed:
        return [
            "neither STATUS.md nor docs/plans/Updates-Completed.md is changed "
            "(see AGENTS.md section 5)"
        ]
    return []


def check_allowed_markdown(rng: str) -> list[str]:
    errors = []
    diff_range = rng.replace("..", "...", 1)
    added = git("diff", "--name-only", "--diff-filter=AR", diff_range).split()
    for path in added:
        if path.lower().endswith(".md") and not matches(path, ALLOWED_MD_FILES):
            errors.append(
                f"{path} is outside the approved markdown list (AGENTS.md section 1); "
                "update an existing doc instead of adding a new file"
            )
    return errors


def check_machine_specific(rng: str) -> list[str]:
    errors = []
    diff_range = rng.replace("..", "...", 1)
    added = git("diff", "--name-only", "--diff-filter=AR", diff_range).split()
    for path in added:
        if matches(path, MACHINE_FILES) and not matches(path, ALLOWED_MACHINE_FILES):
            errors.append(f"{path} is a machine-only file and must not be committed")

    current = None
    for line in git("diff", "-U0", "--no-color", diff_range).splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("+") and current and not matches(current, PATH_CHECK_SKIP):
            hit = HOME_PATH.search(line)
            if hit:
                errors.append(f"{current}: absolute home-folder path {hit.group(0)!r}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="branch or commit the PR targets")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()
    rng = f"{git('merge-base', args.base, args.head).strip()}..{args.head}"

    failed = False
    for name, check in [
        ("Sign-off on every commit", check_signoff),
        ("STATUS.md or Updates-Completed.md updated", check_status),
        ("No unapproved markdown files", check_allowed_markdown),
        ("Nothing machine-specific", check_machine_specific),
    ]:
        errors = check(rng)
        print(f"{'FAIL' if errors else 'ok  '}  {name}")
        for error in errors:
            print(f"      - {error}")
        failed = failed or bool(errors)
    if failed:
        print("\nSee AGENTS.md (sections 4-6) for how to fix these.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
