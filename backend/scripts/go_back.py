"""Go back to the version from before the last update, on an install made with git.

Close the app first. Usage (from backend/):  python scripts/go_back.py

It restores the copy made before the update, says what would be lost, and changes nothing until
you type ``go back``. The newer database is kept under its own name; no file is moved.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
YES = "go back"


def _git(*arguments: str) -> str:
    done = subprocess.run(
        ["git", *arguments], cwd=BACKEND_DIR.parent, capture_output=True, text=True, check=False
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def commit_for(revision: str) -> str:
    """The last version whose newest database step is ``revision``: the one just before the
    commit that brought in the step after it."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    later = [s for s in ScriptDirectory.from_config(config).walk_revisions()
             if s.down_revision == revision]  # fmt: skip
    if not later:
        return ""
    added = _git("log", "--first-parent", "--diff-filter=A", "--format=%H", "--", later[0].path)
    if not added:
        return ""
    return _git("rev-parse", "--short", f"{added.splitlines()[-1]}^1")


def main(argv: list[str]) -> int:
    if argv:
        print(__doc__)
        return 2
    from app import move_state
    from app.services import local_runtime, local_setup
    from app.services.go_back import Report, go_back

    try:
        local_setup.refuse_if_running()
    except RuntimeError as exc:
        print(f"STOPPED: {exc}")
        return 1
    if reason := move_state.clone_refusal() or move_state.unfinished_move():
        print(f"STOPPED: {reason}")
        return 1

    def confirm(report: Report, list_file: Path) -> bool:
        print("\n".join(report.lines()))
        print(f"\nThe whole list, with old and new places, is in {list_file}")
        print(
            "Nothing is moved back: the older version looks for a moved file at its old place.\n"
            "A copy uploaded since is not known to it. After going back everything is paused,\n"
            "approvals are manual and waiting approvals are withdrawn."
        )
        return input(f"Type {YES} to switch, anything else to stop: ").strip() == YES

    def again(report: Report) -> bool:
        return input("Remove again what you had removed since? (yes/no): ").strip() == "yes"

    try:
        local_runtime.start_postgres()
        try:
            done = go_back(confirm, again)
        finally:
            local_runtime.stop_postgres()
    except (RuntimeError, EOFError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"\nThe older database is in use. The newer one is kept as {done.kept}.")
    commit = commit_for(done.revision)
    print("Now switch the code to the matching version, then start the app:")
    print(f"  git checkout {commit or '<the commit you had before the update>'}")
    print("To go forward again later: git switch main, git pull, start the app.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
