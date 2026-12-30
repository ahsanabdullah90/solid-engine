"""Loading another computer's copy across a restart of the app.

The app writes a request and asks the supervisor to start it again. Before anything else reads
the database, the supervisor runs ``scripts/load_copy.py``, which does what is written here.
Three files in the data folder say how far it is, so that a cut at any point is told apart:
``load-request.json``, ``load-running.json`` and ``load-result.json``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app import load_state

logger = logging.getLogger("solid_engine.new_pc")

FETCHED = "from-other-computer"  # below the data folder
CUT_OFF = "Loading the backup was cut off. Nothing changed; try again."
UNKNOWN = (
    "The app could not tell how far loading the backup got. Look at what is here, and try "
    "again if it is empty."
)
NOT_STARTED = (
    "The loaded database did not start, so this computer's own empty database was put back. "
    "The loaded one is kept beside it."
)


def _remove(name: str) -> None:
    load_state.file(name).unlink(missing_ok=True)  # our own request and result files


def ask(dump: Path, place: Path) -> None:
    """Have this copy loaded at the next start. `place` is the backup place it was listed in."""
    _remove("result")
    load_state.write("request", {"dump": str(dump), "place": str(place)})


def result() -> dict[str, Any] | None:
    return load_state.read("result")


def dismiss() -> None:
    """Forget the last result. A loaded database not yet started keeps its way back."""
    if not load_state.unconfirmed() and not load_state.waiting():
        _remove("result")


def _listed(dump: Path, place: Path) -> bool:
    """Only a copy fetched out of a backup, or one lying in the place that was listed."""
    from app.services.local_runtime import data_root

    dump = dump.resolve()
    if dump.suffix != ".dump":
        return False
    if dump.parent == (data_root() / FETCHED).resolve():
        return True
    return dump.parent.name == "db_snapshots" and dump.is_relative_to(place.resolve())


def _loaded_row(copy: str) -> dict[str, Any] | None:
    """What the live database says about having been loaded from this copy, or None."""
    import psycopg

    from app.services import update_restore
    from app.services.local_runtime import db_params

    with update_restore._connect(str(db_params()["database"])) as conn:
        try:
            row = conn.execute(
                "SELECT details FROM audit_logs WHERE action_type = 'LOADED_ON_NEW_COMPUTER' "
                "AND details->>'copy' = %s ORDER BY created_at DESC LIMIT 1",
                (copy,),
            ).fetchone()
        except psycopg.errors.UndefinedTable:
            return None
    return row[0] if row else None


def _loaded(copy: str, kept: str) -> dict[str, Any]:
    return {"state": "loaded", "copy": copy, "kept_database": kept, "confirmed": False}


def _failed(copy: str, message: str) -> dict[str, Any]:
    return {"state": "failed", "copy": copy, "message": message, "confirmed": True}


def run() -> str | None:
    """Do what is waiting. Returns what to say, or None when there was nothing to do."""
    from app.services import new_pc, update_restore

    if (result() or {}).get("state") == "going_back":
        return go_back()
    cut = load_state.read("running")
    if cut is None and load_state.file("running").exists():
        load_state.write("result", _failed("", UNKNOWN))
        _remove("request")
        _remove("running")
        return UNKNOWN
    if cut:  # the last run did not end: the database itself says whether it got through
        copy = Path(cut["dump"]).name
        row = _loaded_row(copy)
        found = _loaded(copy, row["kept_database"]) if row else _failed(copy, CUT_OFF)
        load_state.write("result", found)
        _remove("running")
        return "The backup was loaded." if row else CUT_OFF
    asked = load_state.read("request")
    if not asked:
        _remove("request")  # one that cannot be read must not stay
        return None
    load_state.file("request").replace(load_state.file("running"))
    dump = Path(asked["dump"])
    try:
        if not _listed(dump, Path(asked["place"])):
            raise new_pc.NewPcError("That is not a copy from the backup place. Nothing changed.")
        found = _loaded(dump.name, new_pc.load_copy(dump))
        said = "The backup was loaded."
    except update_restore.UpdateRestoreError as exc:
        found = _failed(dump.name, str(exc))
        said = f"The backup was not loaded: {exc}"
    except Exception:  # whatever it is, the app must still start on the database it has
        logger.exception("Loading the copy stopped")
        said = "The backup was not loaded: an unexpected error. The details are in the log."
        found = _failed(dump.name, said)
    load_state.write("result", found)
    _remove("running")
    return said


def go_back() -> str:
    """Put the empty database back, for a loaded one that never started.

    "going_back" is written before the swap, so that a cut around it is finished at the next
    start: by then only the live database says whether the swap was made.
    """
    from app.services import update_restore
    from app.services.local_runtime import db_params

    found = result() or {}
    cut = found.get("state") == "going_back"
    if not (cut or load_state.unconfirmed()):
        raise update_restore.UpdateRestoreError("There is no load to take back.")
    with update_restore._plain_errors("Putting the empty database back"):
        if not cut:
            load_state.write("result", {**found, "state": "going_back"})
        if not cut or _loaded_row(found["copy"]):
            live = str(db_params()["database"])
            aside = f"{live[:30]}_loaded_{datetime.now(UTC):%Y%m%d_%H%M%S_%f}"
            update_restore._swap(live, found["kept_database"], aside)
    went_back = {"state": "went_back", "copy": found["copy"], "message": NOT_STARTED}
    load_state.write("result", {**went_back, "confirmed": True})
    return NOT_STARTED
