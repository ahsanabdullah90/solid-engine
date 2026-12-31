"""The move part: the only thing that runs while the installed app asks whether to bring over an
old copy's data, and while it does.

It has no database. It serves the screen and ``/api/move``, to this computer only, and drives
``services/folder_move.Move``. When the question is settled it says so to the supervisor, which
ends it and starts the app.

What is shown to the person may name folders; the log never does.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import move_state, part_status, paths
from app.api.request_guard import OTHER_SITE, from_another_site
from app.config import control_center_origins
from app.screens import screen_routes
from app.services import folder_picker
from app.services.folder_move import Move, MoveRefused, leaving_ends_cancel

logger = logging.getLogger("solid_engine.move")


class MoveStatus(BaseModel):
    question: str  # offer | confirm | resume | leave
    step: str | None  # how far the move is, by the journal
    old_folder: str | None
    running: bool
    cancelling: bool
    can_cancel: bool
    problem: str | None  # why the last thing asked for did not happen
    left_behind: str | None  # after a cancel: where the half copy is, with its secrets
    left_behind_bytes: int
    old_folder_gone: bool  # connect it, keep a finished copy, or start fresh
    can_keep: bool  # the copy is finished and may be kept without the old folder


class Begin(BaseModel):
    folder: str
    models: bool = True


class Fresh(BaseModel):
    confirmed: bool  # the person was told what cannot be taken back


class Chosen(BaseModel):
    path: str | None


class Mover:
    """One thing at a time, in a thread of its own, so that the screen stays answered."""

    def __init__(self, home: Path, done: Path, move: Move | None = None) -> None:
        self.move = move or Move(home)
        self._done = done
        self._busy = threading.Lock()
        self.thread: threading.Thread | None = None
        self.problem: str | None = None
        self._left: tuple[str, int] | None = None  # measured once: it is the whole data folder

    @property
    def running(self) -> bool:
        return self._busy.locked()

    def do(self, what: Callable[[], object]) -> None:
        if not self._busy.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="The move is busy. Wait, or cancel.")
        self.problem = None
        self._left = None
        self.move.cancel_asked.clear()  # a cancel asked of an earlier step is not for this one

        def work() -> None:
            try:
                with part_status.busy("copying your data"):
                    what()
                self._tell_when_settled()
            except (MoveRefused, move_state.Unreadable, move_state.MoveBusy) as exc:
                self.problem = str(exc)
            except Exception as exc:  # the person has to hear of it, whatever it is
                logger.error("The move stopped: %s", type(exc).__name__)
                self.problem = f"The move stopped ({type(exc).__name__}). Try again, or cancel."
            finally:
                self._busy.release()

        self.thread = threading.Thread(target=work, name="move", daemon=True)
        self.thread.start()

    def _tell_when_settled(self) -> None:
        """Copied and checked, or not wanted: the supervisor goes on to start the app."""
        journal = self.move.journal()
        fresh = journal is None and self.move.at_start() == "normal"
        kept = journal is not None and journal.state == move_state.DONE
        copied = (
            journal is not None
            and journal.state == move_state.SWITCHED
            and not leaving_ends_cancel(journal)  # the person is asked first
        )
        if fresh or copied or kept:
            self._done.parent.mkdir(parents=True, exist_ok=True)
            self._done.write_text("done", encoding="utf-8")

    def cancel(self) -> None:
        if self.running:
            self.move.cancel_asked.set()  # the move's own thread acts on it between two steps
        else:
            self.do(self.move.cancel)

    def status(self) -> MoveStatus:
        """Reads only."""
        problem = self.problem
        try:
            journal = self.move.journal()
        except move_state.Unreadable as exc:
            return _status("resume", running=self.running, problem=str(exc))
        if journal is None:
            return _status("offer", running=self.running, problem=problem)
        state = journal.state
        cancelled = state == move_state.CANCELLED
        question = "offer" if cancelled else "resume"
        if state == move_state.MARKING:
            question = "confirm"
        elif state == move_state.SWITCHED and leaving_ends_cancel(journal):
            question = "leave"
        gone = not cancelled and not self.running and not Path(journal.clone).is_dir()
        finished = gone and state == move_state.SWITCHED
        if gone:
            question = "resume"  # nothing that needs the old folder is offered
            choices = "keep the data copied here, or start fresh" if finished else "or start fresh"
            problem = (
                f"The old folder {journal.clone} cannot be reached. Connect its drive and try "
                f"again, {choices}. That copy stays stopped: to use it again, run in its "
                f"backend folder: {move_state._cancel_command()}"
            )
        left: tuple[str, int] | None = None
        if cancelled and not self.running:
            if self._left is None:
                folder, size = self.move.left_behind()
                self._left = str(folder), size
            left = self._left
        return _status(
            question,
            step=state,
            old_folder=journal.clone,
            running=self.running,
            cancelling=self.running and self.move.cancel_asked.is_set(),
            can_cancel=journal.can_cancel and not cancelled and not gone,
            problem=problem,
            left_behind=left[0] if left else None,
            left_behind_bytes=left[1] if left else 0,
            old_folder_gone=gone,
            can_keep=finished,
        )


def _status(question: str, **said: object) -> MoveStatus:
    nothing = dict(
        step=None,
        old_folder=None,
        running=False,
        cancelling=False,
        can_cancel=False,
        problem=None,
        left_behind=None,
        left_behind_bytes=0,
        old_folder_gone=False,
        can_keep=False,
    )
    return MoveStatus.model_validate({**nothing, **said, "question": question})


def create_app(mover: Mover) -> FastAPI:
    app = FastAPI(title="Solid Engine: moving your data", docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(control_center_origins()),
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def require_control_center_header(request: Request, call_next):  # as in app/main.py
        if request.url.path.startswith("/api/") and from_another_site(
            request.headers, control_center_origins()
        ):
            return JSONResponse(status_code=403, content={"detail": OTHER_SITE})
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("x-solid-request") != "1":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Change requests must come from the Control Center."},
                )
        return await call_next(request)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "moving"}

    @app.get("/api/move")
    def move_status() -> MoveStatus:
        return mover.status()

    @app.post("/api/move/pick")
    async def pick() -> Chosen:
        try:
            return Chosen(path=await asyncio.to_thread(folder_picker.pick_folder))
        except folder_picker.PickerUnavailable as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/move/begin", status_code=202)
    def begin(wanted: Begin) -> None:
        folder = Path(wanted.folder).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise HTTPException(status_code=422, detail="Choose the old copy's folder.")
        mover.do(lambda: mover.move.begin(folder, models=wanted.models))

    @app.post("/api/move/resume", status_code=202)
    def resume() -> None:
        mover.do(mover.move.run)

    @app.post("/api/move/keep", status_code=202)
    def keep(answer: Fresh) -> None:
        if not answer.confirmed:
            raise HTTPException(status_code=422, detail="Confirm that you want to keep the copy.")
        mover.do(mover.move.keep_copy)

    @app.post("/api/move/leave", status_code=202)
    def leave() -> None:
        """From here there is no way back: the person said go on."""
        mover.do(mover.move.before_check_start)

    @app.post("/api/move/cancel", status_code=202)
    def cancel() -> None:
        mover.cancel()

    @app.post("/api/move/fresh", status_code=202)
    def fresh(answer: Fresh) -> None:
        if not answer.confirmed:
            raise HTTPException(status_code=422, detail="Confirm that you want to start fresh.")
        mover.do(mover.move.start_fresh)

    app.router.routes.extend(screen_routes())
    return app


app = create_app(Mover(paths.DATA_HOME, paths.MOVE_DONE_FILE))
