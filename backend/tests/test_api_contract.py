"""Every route, sent made-up requests built from the API description, inside the test process.

It runs against the disposable test database and temporary folders only. Starting programs and
reaching any other computer or local service is blocked, so nothing outside can be touched.
A route fails the test when it crashes, or when its answer does not fit the description.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import socket
import subprocess
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import schemathesis
from arq.connections import RedisSettings
from hypothesis import HealthCheck, Phase, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from schemathesis.python import asgi
from schemathesis.specs.openapi.checks import response_schema_conformance
from sqlalchemy.engine import make_url

from app.config import settings
from app.db import models
from app.db.models_expiry import TrackedExpiry
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_rules import SmartRule
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.modules.cloud_storage import routes_cloud
from app.services import secret_store

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1", reason="needs a disposable PostgreSQL (RUN_DB_TESTS=1)"
)

# Routes that are not called, each with the reason. A new route is tested unless it is added here.
LEFT_OUT = {
    "POST /api/system/addons/{key}/install": "installs programs",
    "POST /api/system/stop": "stops the app",
    "POST /api/audits/cli/run": "starts programs",
    "POST /api/backup/run": "runs a backup",
    "POST /api/backup/schedules/{schedule_id}/run": "runs a backup",
    "POST /api/backup/restic/setup": "starts restic and stores its password",
    "POST /api/backup/restic/snapshot": "runs a backup",
    "POST /api/backup/restic/check": "starts restic",
    "POST /api/backup/snapshots/{audit_id}/restore-test": "restores a backup",
    "POST /api/quarantine/purge": "deletes files for good",
    "POST /api/cloud/index": "reads cloud storage",
    "POST /api/cloud/reconcile": "reads cloud storage",
    "POST /api/cloud/upload/{record_id}": "sends a file to cloud storage",
    "POST /api/cloud/offload/{record_id}": "checks cloud storage and moves a file",
    "POST /api/drives/{volume_id}/eject": "Windows shell action on a drive",
    "POST /api/drives/{volume_id}/reconnect": "Windows shell action on a drive",
    "PATCH /api/settings/api-keys": "writes keys on this computer",
    "POST /api/settings/api-keys/test": "calls the cloud AI providers",
}
EXAMPLES = 15
# Body fields that name a place on disk: whatever is made up for them is moved into the sandbox.
PATH_FIELDS = {
    "accept_path",
    "root_path",
    "new_path",
    "path",
    "paths",
    "backup_target",
    "folder_path",
    "target_path",
    "canonical_folder",
    "auto_move_folder",
    "path_prefix",
    "override_destination",
    "folder",
}
# Fields whose name suggests a place on disk but which hold a number or a yes/no.
NOT_PLACES = {
    "folder_levels",
    "folder_template",
    "folder_id",
    "keep_folder_local",
    "private_folder_ids",
}  # folder_id is an id

schema = schemathesis.openapi.from_dict(app.openapi())
OPERATIONS = {
    f"{result.ok().method.upper()} {result.ok().path}": result.ok()
    for result in schema.get_all_operations()
}
# DELETE routes run last, and removing the watched folder last of all, so that the other routes
# still find the seeded things.
CALLED = sorted(
    (name for name in OPERATIONS if name not in LEFT_OUT),
    key=lambda name: (name.startswith("DELETE "), name == "DELETE /api/roots/{root_id}"),
)


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("contract")


async def _reset_database(seed_folder: Path | None) -> dict[str, str]:
    """Empty the test database; with a folder, add one of each thing a route may look up."""
    await engine.dispose(close=False)  # connections another test's event loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.drop_all)
    ids: dict[str, str] = {}
    if seed_folder is not None:
        await create_tables_dev()
        async with AsyncSessionLocal() as db:
            root = models.WatchedRoot(name="sandbox", root_path=str(seed_folder))
            category = models.Category(name="Papers")
            db.add_all([root, category])
            await db.flush()
            assets = []
            for name in ("one.txt", "two.txt"):
                file = seed_folder / name
                file.write_text("the same words", encoding="utf-8")
                assets.append(
                    models.Asset(
                        root_id=root.id,
                        full_path=str(file),
                        filename=name,
                        ext=".txt",
                        size_bytes=file.stat().st_size,
                        sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
                        status=models.AssetStatus.INDEXED,
                    )
                )
            db.add_all(assets)
            await db.flush()
            group = models.DuplicateGroup(match_type=models.DuplicateMatchType.EXACT)
            proposal = models.ActionProposal(
                asset_id=assets[0].id,
                action_type=models.ProposalActionType.MOVE,
                payload={"destination_path": str(seed_folder / "filed" / "one.txt")},
            )
            expiry = TrackedExpiry(
                asset_id=assets[0].id,
                title="Passport",
                expires_on=date.today() + timedelta(days=30),
            )
            rule = SmartRule(
                name="Text files",
                target_type=models.LinkTargetType.CATEGORY,
                target_id=category.id,
            )
            incident = SystemIncident(
                service="api",
                severity=IncidentSeverity.WARNING,
                error_code="SEEDED",
                message="A seeded incident",
                created_at=datetime.now(UTC),
            )
            db.add_all([group, proposal, expiry, rule, incident])
            await db.flush()
            db.add_all(models.DuplicateMember(group_id=group.id, asset_id=a.id) for a in assets)
            await db.commit()
            ids = {
                "root_id": str(root.id),
                "asset_id": str(assets[0].id),
                "project_id": str(category.id),
                "group_id": str(group.id),
                "proposal_id": str(proposal.id),
                "expiry_id": str(expiry.id),
                "rule_id": str(rule.id),
                "incident_id": str(incident.id),
            }
    await engine.dispose()
    return ids


@pytest.fixture(scope="module")
def seeded(sandbox: Path) -> Iterator[dict[str, str]]:
    database = make_url(settings.database_url).database or ""
    assert "test" in database, f"refusing to empty a database not named for tests: {database}"
    folder = sandbox / "watched"
    folder.mkdir()
    saved = dict(settings.__dict__)  # PATCH routes change settings in this process
    try:
        yield asyncio.run(_reset_database(folder))
    finally:
        settings.__dict__.update(saved)
        asyncio.run(_reset_database(None))


@pytest.fixture(autouse=True)
def _nothing_outside(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No programs, no other computer or local service, and no writes outside the sandbox."""

    def no_programs(*_: Any, **__: Any) -> None:
        raise OSError("blocked by the contract test: starting a program")

    monkeypatch.setattr(subprocess.Popen, "__init__", no_programs)
    monkeypatch.setattr(os, "system", no_programs)
    monkeypatch.setattr(os, "startfile", no_programs, raising=False)
    monkeypatch.setattr(
        routes_cloud, "is_rclone_available", lambda: False
    )  # the same on a PC that has rclone

    database_port = make_url(settings.database_url).port or 5432

    def only_the_database(real: Any) -> Any:
        def connect(sock: socket.socket, address: Any) -> Any:
            if isinstance(address, tuple) and address[1] != database_port:
                raise ConnectionRefusedError("blocked by the contract test")
            return real(sock, address)

        return connect

    monkeypatch.setattr(socket.socket, "connect", only_the_database(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", only_the_database(socket.socket.connect_ex))

    # There is no job queue here: give up at once instead of retrying for five seconds.
    build = RedisSettings.__init__

    def try_once(self: RedisSettings, *args: Any, **kwargs: Any) -> None:
        build(self, *args, **kwargs)
        self.conn_retries = 0

    monkeypatch.setattr(RedisSettings, "__init__", try_once)

    home = sandbox / "home"
    home.mkdir(exist_ok=True)
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(settings, "models_dir", str(sandbox / "models"))
    monkeypatch.setattr(settings, "thumbnail_cache_dir", str(sandbox / "thumbnails"))
    monkeypatch.setattr(secret_store, "SECRETS_DIR", sandbox / "secrets")
    for key in ("anthropic_api_key", "deepseek_api_key"):
        monkeypatch.setattr(settings, key, None)


def _inside(sandbox: Path, value: Any, use_folder: bool) -> Any:
    if isinstance(value, list):
        return [_inside(sandbox, item, use_folder) for item in value]
    if not isinstance(value, str):
        return value
    if use_folder:
        return str(sandbox / "watched")
    name = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:12]
    return str(sandbox / "made-up" / name)


def _sandboxed(sandbox: Path, body: Any, use_folder: bool) -> Any:
    if isinstance(body, list):
        return [_sandboxed(sandbox, item, use_folder) for item in body]
    if not isinstance(body, dict):
        return body
    return {
        name: (_inside if name in PATH_FIELDS else _sandboxed)(sandbox, value, use_folder)
        for name, value in body.items()
    }


def _field_names(part: Any, components: dict[str, Any], seen: frozenset[str]) -> Iterator[str]:
    if isinstance(part, list):
        for item in part:
            yield from _field_names(item, components, seen)
    if not isinstance(part, dict):
        return
    ref = part.get("$ref", "").rsplit("/", 1)[-1]
    if ref and ref not in seen:
        yield from _field_names(components[ref], components, seen | {ref})
    yield from part.get("properties", {})
    for value in part.values():
        yield from _field_names(value, components, seen)


def test_every_body_field_naming_a_place_is_sandboxed() -> None:
    description = app.openapi()
    bodies = [
        operation["requestBody"]
        for path in description["paths"].values()
        for operation in path.values()
        if "requestBody" in operation
    ]
    names = set(_field_names(bodies, description["components"]["schemas"], frozenset()))
    places = {name for name in names if any(w in name for w in ("path", "folder", "dest", "dir"))}
    assert sorted(places - PATH_FIELDS - NOT_PLACES) == []


def test_every_route_left_out_exists() -> None:
    assert sorted(set(LEFT_OUT) - set(OPERATIONS)) == []


@pytest.mark.parametrize("label", CALLED)
def test_route_matches_its_description(label: str, sandbox: Path, seeded: dict[str, str]) -> None:
    operation = OPERATIONS[label]

    @hypothesis_settings(
        max_examples=EXAMPLES,
        deadline=None,
        database=None,
        derandomize=True,  # the same requests every run, so a failure can be repeated
        phases=[Phase.explicit, Phase.generate],
        suppress_health_check=list(HealthCheck),
    )
    @given(case=operation.as_strategy(), known=st.booleans())
    def send(case: Any, known: bool) -> None:
        if known:  # half the time ask for something that exists
            for name, value in seeded.items():
                if name in (case.path_parameters or {}):
                    case.path_parameters[name] = value
        if isinstance(case.body, dict):
            case.body = _sandboxed(sandbox, case.body, known)

        with asgi.get_client(app, raise_app_exceptions=False) as client:
            response = case.call(
                base_url="http://localhost", session=client, headers={"X-Solid-Request": "1"}
            )

        # 503 is the app saying a local service (Redis, Ollama) is not running, as here.
        assert response.status_code < 500 or response.status_code == 503, (
            f"{label} crashed: {case.path_parameters} {case.query} {case.body!r}\n{response.text}"
        )
        case.validate_response(response, checks=[response_schema_conformance])

    send()


def test_ids_are_used() -> None:
    """The seeded ids reach the routes that take them (a renamed parameter would skip them)."""
    used = {
        parameter["name"]
        for operation in OPERATIONS.values()
        for parameter in operation.definition.raw.get("parameters", [])
        if parameter.get("in") == "path"
    }
    assert {"root_id", "asset_id", "group_id", "expiry_id", "rule_id", "incident_id"} <= used
