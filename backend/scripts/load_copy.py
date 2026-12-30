"""Load another computer's database copy, if the app asked for it (`services/new_pc_steps.py`).

Both launchers' supervisor runs this before the database is updated and before the app starts.
`--back` puts the empty database back after a loaded one did not start.
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))


def main(argv: list[str]) -> int:
    from app.services import new_pc_steps, update_restore

    try:
        said = new_pc_steps.go_back() if "--back" in argv else new_pc_steps.run()
    except update_restore.UpdateRestoreError as exc:
        print(f"ERROR: {exc}")
        return 1
    if said:
        print(said)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
