"""Does a database folder made with pgserver open unchanged with the pinned PostgreSQL files?

Run from the repository on a throwaway machine, with the backend installed with its `local` extra:

    python .github/scripts/db_files.py

It makes its own database folder in a temporary place, starts it on a free port with the app's own
options, and goes pgserver, pinned files, pgserver, pinned files. Every step must see the rows and
get the same search answers as the step before. Nothing outside that folder and
.solid_runtime/postgres is written.
"""

from __future__ import annotations

import asyncio
import os
import random
import secrets
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

import asyncpg  # noqa: E402
from app.services import local_runtime as runtime  # noqa: E402

USER = "solid_user"
DATABASE = "solid_engine"
ROWS, MORE, QUERIES = 2000, 100, 5


def say(text: str) -> None:
    print(f"[db-files] {text}", flush=True)


def vector(seed: int) -> str:
    rng = random.Random(seed)
    return "[" + ",".join(f"{rng.uniform(-1, 1):.6f}" for _ in range(1024)) + "]"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Cluster:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.pgdata = work / "pgdata"
        self.log = work / "postgres.log"
        self.port = free_port()
        self.password = secrets.token_hex(12)

    def run(self, binary, name: str, *args: str, quiet: bool = False) -> None:
        program = binary(name)
        if program is None:
            raise SystemExit(f"{name} was not found.")
        env = {**os.environ, "PGPASSWORD": self.password}
        # pg_ctl gets no pipes: the server would inherit them and the call would never return.
        out = subprocess.DEVNULL if quiet else None
        done = subprocess.run(
            [program, *args], check=False, env=env, stdout=out, stderr=out, timeout=300
        )
        if done.returncode != 0:
            tail = self.log.read_text(errors="replace")[-2000:] if self.log.exists() else ""
            raise SystemExit(f"{name} failed with {done.returncode}.\n{tail}")

    def client(self, binary, name: str, *args: str) -> None:
        where = ["-h", "localhost", "-p", str(self.port), "-U", USER]
        self.run(binary, name, *where, *args)

    def create(self, binary) -> None:
        pwfile = self.work / "initdb.pw"
        pwfile.write_text(self.password, encoding="utf-8")
        options = ["-A", "scram-sha-256", "-E", "UTF8"]  # as local_runtime does
        self.run(
            binary, "initdb", "-D", str(self.pgdata), "-U", USER, f"--pwfile={pwfile}", *options
        )

    @contextmanager
    def server(self, binary):
        options = f"-p {self.port} -c listen_addresses=localhost"
        start = ["-D", str(self.pgdata), "-o", options, "-l", str(self.log), "-w", "-t", "120"]
        self.run(binary, "pg_ctl", *start, "start", quiet=True)
        try:
            yield
        finally:
            self.run(
                binary, "pg_ctl", "-D", str(self.pgdata), "-m", "fast", "-w", "stop", quiet=True
            )

    async def connect(self, database: str = DATABASE):
        return await asyncpg.connect(
            host="localhost", port=self.port, user=USER, password=self.password, database=database
        )

    def url(self) -> str:
        return f"postgresql+asyncpg://{USER}:{self.password}@localhost:{self.port}/{DATABASE}"


async def add_rows(cluster: Cluster, first: int, count: int) -> None:
    """Files with vectors, written as the app writes them."""
    from app.db.models import Asset, WatchedRoot
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    engine = create_async_engine(cluster.url())
    async with AsyncSession(engine) as db:
        root = WatchedRoot(name=f"Made up {first}", root_path=f"made-up/{first}")
        db.add(root)
        await db.flush()
        for n in range(first, first + count):
            db.add(
                Asset(
                    root_id=root.id,
                    full_path=f"made-up/{first}/{n}.txt",
                    filename=f"{n}.txt",
                    embedding=[float(x) for x in vector(n)[1:-1].split(",")],
                )
            )
        await db.commit()
    await engine.dispose()


async def facts(cluster: Cluster) -> dict:
    """What must be the same whichever program opened the folder."""
    db = await cluster.connect()
    try:
        await db.execute("SET enable_seqscan = off")  # the answers must come from the HNSW index
        search = "SELECT filename FROM assets ORDER BY embedding <=> $1::text::vector LIMIT 10"
        plan = await db.fetch(f"EXPLAIN {search}", vector(-1))
        if "ix_assets_embedding_hnsw" not in "\n".join(r[0] for r in plan):
            raise SystemExit("The search did not use the HNSW index.")
        answers = [
            [r[0] for r in await db.fetch(search, vector(-q))] for q in range(1, QUERIES + 1)
        ]
        row = await db.fetchrow(
            "SELECT datcollate, datctype, pg_encoding_to_char(encoding) AS encoding, "
            "(SELECT extversion FROM pg_extension WHERE extname = 'vector') AS vector "
            "FROM pg_database WHERE datname = current_database()"
        )
        return {
            "files": await db.fetchval("SELECT count(*) FROM assets"),
            "answers": answers,
            **dict(row),
        }
    finally:
        await db.close()


async def server_version(cluster: Cluster) -> str:
    db = await cluster.connect("postgres")
    try:
        return await db.fetchval("SHOW server_version")
    finally:
        await db.close()


async def execute(cluster: Cluster, sql: str, database: str = DATABASE) -> None:
    db = await cluster.connect(database)
    try:
        await db.execute(sql)
    finally:
        await db.close()


def expect(cluster: Cluster, wanted: dict, step: str) -> None:
    found = asyncio.run(facts(cluster))
    for key, value in wanted.items():
        if found[key] != value:
            raise SystemExit(f"{step}: {key} changed from {value!r} to {found[key]!r}.")
    say(
        f"{step}: {found['files']} files, the same {QUERIES} search answers, vector {found['vector']}"
    )


def main() -> int:
    runtime.download_postgres()
    old, new = runtime.pgserver_binary, runtime.pinned_pg_binary
    # A plain folder, not tempfile's: on Windows its owner-only rights shut out initdb, which
    # gives up administrator rights. The machine is thrown away, so it is left in place.
    scratch = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    scratch = scratch / f"solid-db-files-{secrets.token_hex(4)}"
    scratch.mkdir()
    cluster = Cluster(scratch)
    cluster.create(old)

    with cluster.server(old):
        say(f"made with PostgreSQL {asyncio.run(server_version(cluster))} (pgserver)")
        asyncio.run(execute(cluster, f'CREATE DATABASE "{DATABASE}"', "postgres"))
        env = {**os.environ, "DATABASE_URL": cluster.url()}
        migrate = [sys.executable, "-m", "alembic", "upgrade", "head"]
        subprocess.run(migrate, cwd=BACKEND, env=env, check=True)
        asyncio.run(add_rows(cluster, 1, ROWS))
        made = asyncio.run(facts(cluster))
        say(f"{made['files']} files; {made['encoding']}, {made['datcollate']}")

    with cluster.server(new):
        say(f"opened with PostgreSQL {asyncio.run(server_version(cluster))} (pinned files)")
        expect(cluster, made, "pinned files")
        asyncio.run(add_rows(cluster, ROWS + 1, MORE))
        added = asyncio.run(facts(cluster))
        dump = cluster.work / "check.dump"
        cluster.client(new, "pg_dump", "-d", DATABASE, "--format=custom", "-f", str(dump))
        cluster.client(new, "createdb", "restore_check_ci")
        strict = ["--no-owner", "--no-privileges", "--exit-on-error"]
        cluster.client(new, "pg_restore", *strict, "-d", "restore_check_ci", str(dump))
        cluster.client(new, "dropdb", "restore_check_ci")
        say("dump and restore check passed with the pinned tools")

    with cluster.server(old):
        expect(cluster, added, "back on pgserver")
        asyncio.run(add_rows(cluster, ROWS + MORE + 1, MORE))
        asyncio.run(execute(cluster, f'REINDEX DATABASE "{DATABASE}"'))
        rebuilt = asyncio.run(facts(cluster))

    with cluster.server(new):
        expect(cluster, rebuilt, "forward again")

    log = cluster.log.read_text(errors="replace").splitlines()
    notable = [x for x in log if any(w in x for w in ("WARNING", "ERROR", "FATAL", "PANIC"))]
    say(f"server log: {len(notable)} warnings or errors")
    for line in notable[:20]:
        say(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
