---
status: accepted
date: 2026-12-17
---

# Use two cloud AI providers: Claude first, DeepSeek as backup

## Context and problem

Sorting and some reading tasks can use a cloud model. The first version (2026-12-11) sent text to DeepSeek first and passed images and unsure answers to Claude.

## Options considered

- Claude Haiku first, DeepSeek only when Claude gives no answer
- DeepSeek first, Claude for images and unsure answers (the first version)

## Decision

Chosen: Claude Haiku first. The owner decided this on 2026-12-17 ([`STATUS.md`](../../STATUS.md), "Sorting").
DeepSeek is kept as the backup for when Claude is unavailable.
Why the order was changed: reason not recorded.

## Consequences

- Good: sorting can still use the cloud when Claude has no answer.
- Bad: two keys, two SDKs and two price lists to keep up to date, and two services that may receive a file's text.
- Both are only for files that pass the privacy gate, and every call counts against the daily spend limit (safety rules 4 and 6 in [`AGENTS.md` §8](../../AGENTS.md#8-safety-invariants-never-weaken-these)).

## Confirmation

Tests of the routing and of the privacy gate in `backend/tests/`.

## More information

`route_after_privacy` and `route_after_claude` in `backend/app/modules/sorting/nodes.py`; model names in `backend/app/config.py`.
