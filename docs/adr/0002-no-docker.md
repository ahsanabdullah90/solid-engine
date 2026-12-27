---
status: accepted
date: 2026-12-13
---

# Run PostgreSQL and Redis natively, without Docker

## Context and problem

The first version started PostgreSQL and Redis with Docker Compose.
The app has to install and run from a fresh clone on any Windows 10/11 computer.

## Options considered

- Native programs started by the launcher
- Docker Compose

## Decision

Chosen: native programs.
Docker became optional on 2026-12-12 (commit `33cfebc`) and its compose file was removed on 2026-12-13 (commit `d522308`).
Neither commit says why Docker was dropped: reason not recorded.
The owner's rule that the app runs on any Windows computer ([`AGENTS.md` §6](../../AGENTS.md#6-nothing-tied-to-one-computer-windows-first)) fits this choice.

## Consequences

- Good: nothing extra to install; PostgreSQL and `pgvector` come from the `pgserver` Python package.
- Bad: Redis has no official Windows build, so the app downloads a pinned, hash-checked community build (`redis-windows`).
- Bad: the app manages ports, data folders and server shutdown itself.

## Confirmation

[`docs/SETUP.md`](../SETUP.md) describes a setup with no Docker; reviewers check that no change requires it.

## More information

`backend/app/services/local_runtime.py`, `backend/scripts/local_services.py`.
