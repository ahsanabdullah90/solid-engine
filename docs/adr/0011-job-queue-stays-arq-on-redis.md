---
status: accepted
date: 2026-12-28
---

# What runs the job queue on a PC without developer tools: ARQ on the Redis we ship

## Context and problem

The installer is for computers with no developer tools. The app queues background work with ARQ on
Redis, and on Windows the launcher downloads a pinned, hash-checked Redis build on first run.

## Options considered

- Stay on ARQ with that Redis build.
- Move the jobs to Procrastinate on the PostgreSQL database the app already runs.
- Keep ARQ and replace the Redis build with Garnet.

## Decision

Chosen: stay on ARQ with the Redis we ship, because it already needs no developer tools and changes
nothing. Procrastinate would be a move of several pull requests; Garnet keeps ARQ's limits and adds
the .NET runtime.

## Consequences

- Good: no change to the queue, its data or the launcher.
- Bad: ARQ is in maintenance mode (security fixes only) and needs `redis` below 6. The Redis build
  for Windows is a community build, not one from Redis.

## Confirmation

Look again if one of these happens:

- ARQ stops getting security fixes, or blocks a Python or redis-py upgrade the app needs.
- The redis-windows project stops publishing the security releases of Redis 7.4.
- A public release is planned: check the licence first. Redis 7.4 is under RSALv2 or SSPLv1, which
  restrict offering Redis as a service; bundling it in an installer means distributing it under
  those terms. Redis 8 adds AGPLv3 as a third choice.

## More information

If the queue ever moves, Procrastinate is preferred over Garnet, because it removes a server.
Code: `backend/app/services/job_queue.py`, `backend/app/services/local_runtime.py`.
