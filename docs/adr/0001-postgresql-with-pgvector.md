---
status: accepted
date: 2026-12-11
---

# Keep data and search vectors in PostgreSQL with pgvector

## Context and problem

The app stores a file catalogue, approvals, an audit log, and a search vector for each file and text chunk.

## Options considered

- PostgreSQL 16 with the `pgvector` extension
- A separate vector database (Chroma, Qdrant or Milvus)

## Decision

Chosen: PostgreSQL with `pgvector`.
The recorded reason against a separate vector database is that it is heavy extra infrastructure for an app that runs on one computer.
Why PostgreSQL rather than another relational database: reason not recorded.

## Consequences

- Good: one database holds files, vectors and the saved steps of LangGraph, so one dump covers them all.
- Bad: the app has to start and look after a database server on the user's computer.

## Confirmation

[`docs/ENGINEERING.md`](../ENGINEERING.md) lists a separate vector database as not allowed; reviewers check it.

## More information

Models and HNSW indexes: `backend/app/db/models.py`. How it starts without Docker: [0002](0002-no-docker.md).
