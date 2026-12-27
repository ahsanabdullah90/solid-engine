---
status: accepted
date: 2026-12-11
---

# Move unwanted files to quarantine instead of deleting them

## Context and problem

The app acts on the user's own files, for example on duplicates. A wrong choice must not lose a file.

## Options considered

- Move the file into a dated quarantine folder inside its watched folder
- Delete the file

## Decision

Chosen: quarantine, because the app promises no data loss.
Each move is checked with SHA-256 and written to the audit log, so it can be undone.
The one exception is the quarantine purge that the owner runs, with the conditions in safety rule 1.

## Consequences

- Good: a mistake can be reversed.
- Bad: quarantined files keep using disk space until the owner purges them.

## Confirmation

Safety rule 1 ([`AGENTS.md` §8](../../AGENTS.md#8-safety-invariants-never-weaken-these)) and the tests of the file mover.

## More information

`SafeExecutor.quarantine_asset()` in `backend/app/services/executor.py`.
