---
status: proposed
date: 2026-12-28
---

# Database programs: a pinned download and our own pgvector instead of pgserver

## Context and problem

The `pgserver` package brings PostgreSQL 16.2 and pgvector 0.6.2. Its last release is from June 2024, and it has no build for Python 3.13 or newer. An existing database folder has to keep working.

## Options considered

- Keep `pgserver`.
- Another package or archive of PostgreSQL programs: the `pixeltable-pgserver` wheel, `theseus-rs/postgresql-binaries`, EDB's Windows archive, conda-forge.
- Build PostgreSQL and pgvector ourselves.

## Decision

Chosen: PostgreSQL 16.15 from the `pixeltable-pgserver` 0.7.2 wheel, used as an archive pinned by SHA-256, with pgvector 0.8.7 built by us from the upstream commit. It has the same layout and Windows toolchain (MinGW) as `pgserver`. The wheel's own pgvector was compiled for its build machine's processor and stops the server with "Illegal instruction" on others, so it is never unpacked. Building PostgreSQL ourselves stays the step before an installer or a public release.

## Consequences

- Good: current PostgreSQL and pgvector fixes; a pgvector that runs on any x86-64 processor.
- Bad: our pgvector has to be built and published for each new version. The PostgreSQL programs still come from a small project.
- Windows and Linux on x86-64 only. macOS and arm64 stay on `pgserver` until someone needs them.
- An older database folder is copied once before the new programs open it, and `DB_FILES=pgserver` goes back. A folder the new programs made never opens with `pgserver`, whose pgvector is older.
- Nothing changes on a computer until our pgvector is published and pinned.

## Confirmation

The CI jobs "database files": a folder made by `pgserver` opens with the new programs and again with `pgserver`, and `.github/scripts/cpu_check.py` finds nothing that needs more than a plain x86-64 processor. The update run goes to the new programs, back, and forward.

## More information

`backend/app/services/local_runtime.py`, `.github/scripts/db_files.py`, `.github/scripts/pgvector_build.py`.
