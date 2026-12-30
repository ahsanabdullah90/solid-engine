"""The check start after a move to the installed app's own data folder, and what comes after it.

The move itself runs before the app has a database (``app/move_api.py``). Once it is copied the
app starts with nothing that writes, and the person accepts it or goes back. Both ask the
supervisor to start the app again. A copy of the app that never moved answers "no move".
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import move_state, paths
from app.services import secret_store
from app.services.folder_move import Move, MoveRefused

router = APIRouter(prefix="/api/move", tags=["move"])

DISMISSED = "move-advice.dismissed"


class MoveCheck(BaseModel):
    state: str | None  # check: waiting for accept or cancel | done: advice to show | none
    can_cancel: bool = False
    old_folder: str | None = None
    unopened_secrets: list[str] = []  # stored keys that neither copy could open


def _unopened() -> list[str]:
    names = []
    for path in sorted(secret_store.SECRETS_DIR.glob("*.secret")):
        try:
            secret_store.read_secret(path.stem)
        except (OSError, ValueError, secret_store.SecretStoreError):
            names.append(path.stem)
    return names


@router.get("/check")
def check() -> MoveCheck:
    try:
        journal = move_state.read_journal(paths.DATA_HOME)
    except move_state.Unreadable:
        return MoveCheck(state=None)
    if journal is None:
        return MoveCheck(state=None)
    if journal.state == move_state.SWITCHED:
        return MoveCheck(state="check", can_cancel=journal.can_cancel, old_folder=journal.clone)
    if journal.state == move_state.DONE and not (paths.DATA_HOME / DISMISSED).exists():
        return MoveCheck(state="done", old_folder=journal.clone, unopened_secrets=_unopened())
    return MoveCheck(state=None)


def _answer(what: Callable[[Move], None]) -> None:
    if check().state != "check":
        raise HTTPException(status_code=409, detail="There is no move waiting for an answer.")
    try:
        with Move(paths.DATA_HOME) as move:
            what(move)
    except (MoveRefused, move_state.Unreadable, move_state.MoveBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OSError as exc:  # its drive is off, or it was moved away
        raise HTTPException(
            status_code=409,
            detail="The old folder cannot be reached. Connect its drive and try again, "
            "or restart Solid Engine.",
        ) from exc
    finally:
        # Also after a refusal that found the move cancelled: what runs no longer fits.
        if check().state != "check":
            paths.RESTART_FILE.parent.mkdir(parents=True, exist_ok=True)
            paths.RESTART_FILE.write_text("restart", encoding="utf-8")


@router.post("/accept", status_code=202)
def accept() -> None:
    _answer(Move.accept)


@router.post("/cancel", status_code=202)
def cancel() -> None:
    _answer(Move.cancel)


@router.post("/dismiss", status_code=204)
def dismiss() -> None:
    if check().state != "done":
        raise HTTPException(status_code=409, detail="There is no advice to close.")
    (paths.DATA_HOME / DISMISSED).write_text("closed", encoding="utf-8")
