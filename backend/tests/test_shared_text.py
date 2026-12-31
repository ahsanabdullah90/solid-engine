"""What of an incident may leave this PC in a bug report: no name of a file, folder or project."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from app.config import REPO_ROOT
from app.db.session import engine
from app.services import incidents
from app.services.incidents import LEFT_OUT, redact_for_sharing, serialize_incident, shared_view

APP = Path(__file__).resolve().parents[1] / "app"
# What a message may be built from. A name of a watched folder or a project is replaced by the
# list of them; a full path by the rule for paths; a name the context carries by the context.
# Anything new here needs `names=` at its call, or one of those three.
SAFE_IN_A_MESSAGE = {
    "UVICORN_LOOP",
    "_what_happened(status)",
    "schedule.name",  # carried by the context
    "', '.join(mismatched)",  # project names
    "'; '.join(copies)",  # backup folders, below the place the context carries
    "name",  # a fixed step or provider name
    "reason",  # a fixed sentence, may hold a full path
    "root.name",
    "dependency",
    "exc",  # an error text; full paths go by the rule for paths
    "len(corrupt_paths)",
    "vol.mount_point",  # carried by the context
    "Path(file_path).name",  # carried by the context
    "len(databases)",
    "databases[0]",  # full path
    "len(unreadable)",
    "unreadable[0][0]",  # full path
    "unreadable[0][1]",  # the kind of error
    "state",
    "job_name",
    "job_try",
    "max_tries",
    "what",  # a fixed sentence
}


def _calls() -> list[tuple[str, ast.Call]]:
    found = []
    for path in sorted(APP.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("record_incident"):
                found.append((f"{path.relative_to(APP).as_posix()}:{node.lineno}", node))
    return found


def test_every_incident_message_is_built_from_what_is_known_to_be_hidden() -> None:
    calls = _calls()
    assert len(calls) > 20
    unknown = []
    for where, call in calls:
        keywords = {k.arg: k.value for k in call.keywords}
        if "names" in keywords:
            continue
        for node in ast.walk(keywords["message"]):
            if isinstance(node, ast.FormattedValue):
                if ast.unparse(node.value) not in SAFE_IN_A_MESSAGE:
                    unknown.append((where, ast.unparse(node.value)))
    assert not unknown


# Calls that may name a folder or project which can be gone later: they pass `names=`.
NEEDS_NAMES = {"root.name"}
NAMED_LATER = {"services/folder_guard.py"}  # changes after the work ahead of it is in


def test_a_call_that_names_a_folder_says_so() -> None:
    missing = [
        where
        for where, call in _calls()
        if not any(k.arg == "names" for k in call.keywords)
        and where.split(":")[0] not in NAMED_LATER
        for node in ast.walk(next(k.value for k in call.keywords if k.arg == "message"))
        if isinstance(node, ast.FormattedValue) and ast.unparse(node.value) in NEEDS_NAMES
    ]
    assert not missing


def test_no_context_value_under_any_key_of_any_call_gives_a_name_away() -> None:
    keys: set[str] = set()
    for _, call in _calls():
        for k in call.keywords:
            if k.arg == "context" and isinstance(k.value, ast.Dict):
                keys |= {key.value for key in k.value.keys if isinstance(key, ast.Constant)}
    assert {"filename", "path", "target", "examples", "schedule"} <= keys
    for key in keys - incidents.SHARED_KEYS:
        value = {"Zyxfolder": ["Zyxreport.pdf"]} if key == "examples" else "Zyxreport"
        view = shared_view({"message": "Failed.", "context": {key: value}})
        assert "Zyx" not in json.dumps(view), key
        assert view["context"][key] == LEFT_OUT


def test_names_are_left_out_of_the_shared_text_and_kept_on_this_pc() -> None:
    record = {
        "message": "Folder 'Tax Papers' and Tax: could not read scan of passport.pdf (Acme).",
        "traceback": "OSError: scan of passport.pdf",
        "context": {
            "filename": "scan of passport.pdf",
            "root_id": "r1",
            "provider": "claude",
            incidents.NAMES_KEY: ["Acme"],
        },
    }
    view = shared_view(record, ["Tax", "Tax Papers"])
    text = json.dumps(view)
    for name in ("Tax", "passport", "Acme"):
        assert name not in text
    assert view["context"] == {"filename": LEFT_OUT, "root_id": "r1", "provider": "claude"}
    assert record["message"].startswith("Folder 'Tax Papers'")


def test_the_alerts_page_keeps_the_names_and_not_the_private_list() -> None:
    class Row:
        id = "1"
        service = severity = error_code = "x"
        message = "Acme failed."
        traceback = None
        context = {"filename": "a.pdf", incidents.NAMES_KEY: ["Acme"]}  # noqa: RUF012
        retry_count = 0
        created_at = resolved_at = None

    shown = serialize_incident(Row())  # type: ignore[arg-type]
    assert shown["message"] == "Acme failed." and shown["context"] == {"filename": "a.pdf"}
    assert "Acme" not in shown["shared"]["message"]


@pytest.mark.parametrize("path", ["/data/Zyx/a.txt", "/opt/Zyx papers/tax", "'/x1/Zyx'"])
def test_any_path_of_two_parts_is_hidden(path: str) -> None:
    assert "Zyx" not in redact_for_sharing(f"Could not open {path}")


@pytest.mark.parametrize(
    "text",
    [
        "See http://localhost:8000/docs/page for more",
        "GET /api/roots/123/drop failed",
        "the live feed /ws/events closed",
        "read/write and/or both",
    ],
)
def test_addresses_and_routes_are_not_paths(text: str) -> None:
    assert redact_for_sharing(text) == text


def test_only_the_apps_own_folder_is_shown_as_such() -> None:
    inside = redact_for_sharing(f'File "{REPO_ROOT}/backend/app/main.py", line 3')
    assert "<app>/backend/app/main.py" in inside
    beside = redact_for_sharing(f"Could not open {REPO_ROOT}-Zyx/secret.txt")
    assert "Zyx" not in beside and "<app>" not in beside


async def test_an_incident_leaves_the_callers_unsaved_rows_alone(tmp_path: Path) -> None:
    """The names are not read through the caller's session."""

    class Callers:
        """A session with an invalid unsaved row: any read through it would try to save it."""

        async def scalars(self, _query: object) -> object:
            raise AssertionError("the caller's session was read")

        def add(self, row: object) -> None:
            self.added = row

        async def commit(self) -> None:
            return None

    session = Callers()
    try:
        record = await incidents.record_incident(
            service="x",
            severity="WARNING",
            error_code="X",
            message="Failed.",
            db=session,  # type: ignore[arg-type]
            log_path=tmp_path / "crash.jsonl",
        )
    finally:
        await engine.dispose()  # it opened its own session: no connection outlives this loop
    assert record["error_code"] == "X" and (tmp_path / "crash.jsonl").is_file()
