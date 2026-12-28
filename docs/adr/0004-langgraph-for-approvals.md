---
status: accepted
date: 2026-12-11
---

# Use LangGraph to pause sorting for approval

## Context and problem

Sorting a file has several steps. A suggested move must wait for the owner's approval, possibly for days and across restarts.

## Options considered

- LangGraph, with its saved state in PostgreSQL
- Other options: none recorded

## Decision

Chosen: LangGraph. The workflow pauses with `interrupt()` and `AsyncPostgresSaver` keeps its state.
Why LangGraph rather than a status column and a job queue: reason not recorded.

## Consequences

- Good: a waiting approval survives a restart.
- Bad: LangGraph is a large dependency, and its saved steps need their own cleanup (`backend/app/services/retention.py`).

## Confirmation

Safety rule 5 ([`AGENTS.md` §8](../../AGENTS.md#8-safety-invariants-never-weaken-these)) requires the pause before any AI-suggested move.

## More information

`backend/app/modules/sorting/workflow.py`, `backend/app/modules/sorting/nodes.py`.
