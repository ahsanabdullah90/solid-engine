"""Start, stop or inspect the Docker-free database and Redis.

Usage (from backend/):  python scripts/local_services.py start | stop | status
                         python scripts/local_services.py check-running | ports
                         python scripts/local_services.py restore-check <dump file>
                         python scripts/local_services.py move-data <empty folder outside the app>
                         (move-data changes the live database location: run it only after the owner's OK)
                         python scripts/local_services.py cancel-move

cancel-move takes back a move of the app's data to its own folder, while that is still possible.
A copy that is being moved, or has moved, starts nothing.

check-running fails when a part of this copy of the app was left running.

ports picks free ports for the API and the screen and writes them to .solid_logs/ports.json.

prepare and ready are for the supervisor (scripts/run_app.py), which starts the database and
Redis itself: prepare does everything that comes before that and hands over, on a pipe only,
what to start; ready does what needs them to be up.

restore-check copies a dump into a new throwaway database, reads it back and drops it.
The live database is never changed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check_running() -> int:
    """Runs after an update too, before the new libraries are in: it needs very few of them."""
    try:
        from app.services import local_setup

        local_setup.refuse_if_running()
    except ImportError:
        return 0  # not installed yet, so no part of the app can be running
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


def cancel_move() -> int:
    from app import move_state

    try:
        print(move_state.cancel_from_clone())
    except (move_state.Unreadable, move_state.MoveBusy, move_state.CannotCancel) as exc:
        print(f"STOPPED: {exc}")
        return 1
    return 0


def move_at_start() -> int:
    """For the supervisor of an installed app: what comes before the app is started."""
    from app import paths
    from app.services.folder_move import CHECK, Move, MoveRefused

    try:
        with Move(paths.DATA_HOME) as move:
            question = move.at_start()
            if question == CHECK and not move.before_check_start():
                question = move.at_start()  # cancelled in the old copy: asked again
    except (MoveRefused, OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 1
    print("SOLID_PLAN " + json.dumps({"move": question}), flush=True)
    return 0


def _pick_ports(runtime, local_setup) -> dict[str, int]:
    ports = local_setup.pick_app_ports(
        db_port=int(runtime.db_params()["port"]), redis_port=runtime.redis_port()
    )
    for label, key, wanted in (
        ("The app's API", "api_port", runtime.settings.api_port),
        ("The app's screen", "ui_port", runtime.settings.ui_port),
    ):
        if ports[key] != wanted:
            print(f"Port {wanted} is busy. {label} uses port {ports[key]} this time.")
    return ports


def prepare(runtime, local_setup) -> int:
    from app import move_state
    from app.services import folder_rights, lost_database, lost_database_window

    if sys.stdout.isatty():  # what is handed over holds the Redis password
        print("ERROR: prepare is run by scripts/run_app.py, not by hand.")
        return 2
    lost_database.settle(lost_database_window.Window())
    fresh = not runtime.uses_local_database()
    plan = runtime.prepare_for_supervisor()
    if fresh:  # a database folder just made: the app's alone from the start
        for folder in folder_rights.own_folders():
            folder_rights.keep_private(folder)
    plan.update(_pick_ports(runtime, local_setup))
    plan["move_unfinished"] = move_state.unfinished_move() is not None
    print("SOLID_PLAN " + json.dumps(plan), flush=True)
    return 0


def update_database(action: str, rest: list[str]) -> int:
    """For the updater, with only the database running."""
    from app.services import update_restore

    try:
        if action == "update-copy" and not rest:
            print("SOLID_PLAN " + json.dumps({"dump": update_restore.take_copy().dump}), flush=True)
            return 0
        if action == "update-restore" and len(rest) == 1:
            kept = update_restore.restore_copy(Path(rest[0]))
            print(f"The copy is back. The database of the failed update is kept as {kept}.")
            return 0
    except update_restore.UpdateRestoreError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(__doc__)
    return 2


def move_data(runtime, folder: Path) -> int:
    """Move the database, only while the app is closed: its parts would go on writing."""
    import asyncio

    from app.services.data_move import DataMoveError, load_watched_roots, move_database_folder
    from app.supervisor.lock import app_lock

    held = app_lock()
    if not held.acquire():
        print("STOPPED: Close Solid Engine first, then run this again. Nothing was changed.")
        return 1
    ran_before = runtime.port_open(int(runtime.db_params()["port"]))
    moved = False
    try:
        runtime.start_postgres()  # the app is closed, so most often nothing has started it
        roots = asyncio.run(load_watched_roots())
        print(move_database_folder(folder, watched_roots=roots))
        moved = True
    except DataMoveError as exc:
        print(f"STOPPED: {exc}")
        return 1
    finally:
        if not moved and not ran_before:
            runtime.stop_postgres()
        held.release()
    return 0


def main(argv: list[str]) -> int:
    action = argv[0] if argv else "status"
    if action == "check-running":
        return check_running()
    if action == "cancel-move":
        return cancel_move()
    if action == "move-at-start":
        return move_at_start()
    if action in ("update-copy", "update-restore"):
        return update_database(action, argv[1:])
    if action in ("start", "move-data", "restore-check", "prepare"):
        from app import move_state

        if reason := move_state.clone_refusal():
            print(f"ERROR: {reason}")
            return 1
    from app.services import local_runtime as runtime
    from app.services import local_setup

    try:
        if action == "start":
            print(runtime.start_postgres())
            print(runtime.start_redis())
        elif action == "stop":
            print(runtime.stop_redis())
            print(runtime.stop_postgres())
        elif action == "ports":
            _pick_ports(runtime, local_setup)
        elif action == "prepare":
            return prepare(runtime, local_setup)
        elif action == "ready":
            from app.services import lost_database

            runtime.finish_start()
            lost_database.remember()
        elif action == "note":
            from app.services import lost_database

            lost_database.remember()
        elif action == "restore-check" and len(argv) == 2:
            from datetime import UTC, datetime

            stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
            check_db = f"{runtime.RESTORE_CHECK_PREFIX}{stamp}"
            print(runtime.restore_dump_to_check_database(Path(argv[1]), check_db))
        elif action == "move-data" and len(argv) == 2:
            return move_data(runtime, Path(argv[1]))
        elif action == "status":
            db_port = int(runtime.db_params()["port"])
            for name, port in (("PostgreSQL", db_port), ("Redis", runtime.redis_port())):
                print(f"{name} port {port}: {'up' if runtime.port_open(port) else 'down'}")
        else:
            print(__doc__)
            return 2
    except (runtime.LocalRuntimeError, local_setup.SetupError) as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
