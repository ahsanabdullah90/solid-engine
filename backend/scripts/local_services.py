"""Start, stop or inspect the Docker-free database and Redis.

Usage (from backend/):  python scripts/local_services.py start | stop | status
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import local_runtime as runtime


def main(argv: list[str]) -> int:
    action = argv[0] if argv else "status"
    try:
        if action == "start":
            print(runtime.start_postgres())
            print(runtime.start_redis())
        elif action == "stop":
            print(runtime.stop_redis())
            print(runtime.stop_postgres())
        elif action == "status":
            db_port = int(runtime.db_params()["port"])
            for name, port in (("PostgreSQL", db_port), ("Redis", runtime.redis_port())):
                print(f"{name} port {port}: {'up' if runtime.port_open(port) else 'down'}")
        else:
            print(__doc__)
            return 2
    except runtime.LocalRuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
