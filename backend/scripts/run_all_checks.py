from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def main() -> int:
    run_e2e = "--e2e" in sys.argv
    print("1) Running static wiring & LangGraph compilation check...")
    rc1 = subprocess.run(
        [sys.executable, "scripts/verify_wiring.py"], check=False, cwd=str(BACKEND_DIR)
    ).returncode
    if rc1 != 0:
        return rc1

    print("\n2) Running pytest suite...")
    env = os.environ.copy()
    if run_e2e:
        env["RUN_LIVE_E2E"] = "1"
    if "--parts" in sys.argv:  # side by side: see test_parts.py
        parts = sys.argv[sys.argv.index("--parts") + 1]
        command = [sys.executable, "scripts/test_parts.py", "--parts", parts]
    else:
        command = [sys.executable, "-m", "pytest", "-q"]
    return subprocess.run(command, check=False, cwd=str(BACKEND_DIR), env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
