---
status: accepted
date: 2026-12-27
---

# Screens' data through TanStack Query, with types generated from the API description

## Context and problem

The screens hold their own copy of each answer and load it by hand, so what is on screen can be old, and the answer types in `frontend/src/api/client.ts` are written by hand and can differ from the API. Phase 3F of the expansion plan moves the screens onto the API contract (`backend/openapi.json`), one screen at a time.

## Options considered

For loading data:

- Keep loading by hand in each screen
- TanStack Query

For generating the types:

- `openapi-typescript` in its own folder, with TypeScript 5 and its own lock file
- `swagger-typescript-api`, which installs its own TypeScript 6 beside the screens' TypeScript 7
- `@hey-api/openapi-ts`, which does not run with TypeScript 7
- Wait until `openapi-typescript` accepts TypeScript 7 (no date announced)

## Decision

Chosen: TanStack Query for the screens' data, and `openapi-typescript` in `tools/api-types/`, because it writes a type for every route and adds nothing to what a PC installs for this: its output, `frontend/src/api/schema.d.ts`, is committed.

A live event only marks data as old, and the screen asks again; its content is never put into the data. While the live connection is down, the data is asked again on a slow timer.

## Consequences

- Good: a screen is refreshed by events instead of by timers of its own.
- Good: full CI fails when the committed types differ from the API description.
- Bad: two lock files for npm; the licence and vulnerability checks and Dependabot read both.
- Bad: the generated types say little until a route names a response model. Each screen adds the models for its routes as it moves.

## Confirmation

Full CI regenerates `schema.d.ts` and compares it. `frontend/src/__tests__/live.events.test.tsx` covers the event rules.

## More information

`frontend/src/api/liveEvents.ts`, `frontend/src/api/queryClient.ts`, `tools/api-types/README.md`.
