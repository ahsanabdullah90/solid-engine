---
status: accepted
date: 2026-12-27
---

# Switching features on and off: one registry of modules, checked at run time

## Context and problem

The owner asked that every feature is built and that each can be turned on or off in the app's settings (`STATUS.md`, owner decisions). Core safety parts must never be switchable (`AGENTS.md` §8).

## Options considered

- Register a module's routes and jobs only when it is on (needs a restart, and the API description changes).
- Keep everything registered and check the switch when a route is called or a job starts.
- Separate processes or plug-in packages for each module.

## Decision

Chosen: one registry (`backend/app/module_registry.py`) that names each module's routes and jobs, with everything always registered and the switch checked at run time, because it needs no restart and keeps the saved API description the same. Routes are listed one by one, because some core routes (approvals, quarantine, audit undo) sit in feature files.

## Consequences

- Good: a switch cannot remove a safety part by accident: a route or job outside a module has to be named as always on.
- Bad: every new route or job must be added to the registry; a test fails until it is.
- Switching itself is not built yet: every module is on. Routes, jobs and callers already obey the stored list, and files remember the steps left out so they are caught up later.

## Confirmation

`backend/tests/test_module_registry.py` fails when a route or job is not placed, or when a safety route is inside a module. `backend/tests/test_module_switch.py` switches modules off and checks what is refused and what is not called.

## More information

Module boundaries: [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) §3 and `backend/importlinter.toml`.
