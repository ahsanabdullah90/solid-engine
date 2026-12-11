---
description: Frontend TypeScript/React standards, filesystem path/hash security invariants, and testing/verification requirements.
---

# Frontend, Security & Testing Standards

Apply these rules to `frontend/`, filesystem executors, and automated test suites:

## 1. Frontend Architecture & UX (`frontend/`)
- **Strict TypeScript:** Maintain `"strict": true` (`tsconfig.json`). Never introduce `any` or untyped API responses; keep interfaces in `src/api/client.ts` synchronized with backend Pydantic schemas.
- **Centralized API Client:** Route all HTTP calls through `frontend/src/api/client.ts` using relative `/api/...` paths (proxied by `vite.config.ts`). Never hardcode hostnames or ports inside React components.
- **Resilient Interactive States:** Every async user action (`fetch`, `reconcile`, `index`, `classify`, `resolve`, `decide`, `rollback`) must wrap calls in `try/catch/finally`, disable buttons while in flight, show loading/empty states, and render clear user-facing error/success notices.
- **Crash Visibility & Bug Reporting:** Wrap the app in a global React Error Boundary (`App.tsx`), surface unresolved `ERROR`/`CRITICAL` backend incidents via a visible alert banner/badge, and provide a 1-click redacted **Copy Bug Report** action (see `docs/ERROR_HANDLING_AND_RESILIENCE.md`).
- **XSS & Accessibility:** Rely on React's default escaping (never use `dangerouslySetInnerHTML`), use semantic HTML (`<button>`, `<label>`, `<table>`), and keep Tailwind styling consistent with the `slate-950`/`slate-900` Control Center theme.

## 2. Filesystem & Path Security (`app/services/executor.py`, `app/watcher/`)
- **Path Canonicalization & Containment:** Normalize paths with `Path.resolve()`, validate directory boundaries before serving cached files or executing moves, and ignore `.solid_quarantine` / temp files consistently.
- **Zero-Loss Mutation Invariants:**
  - Verify `sha256` *before* moving (and abort *before* touching disk if a rollback target changed).
  - Verify `sha256` *after* moving (`_verified_move`) and never overwrite existing files (`_unique_destination`).
  - Never hard-delete user files—soft-delete exclusively into `.solid_quarantine/YYYY-MM-DD/` with a reversible `AuditLog`.

## 3. Testing & Verification Standards (`backend/tests/`)
- **Isolated, Deterministic Tests:**
  - Use `pytest` `tmp_path` fixtures for all filesystem, hashing, extractor, and executor tests.
  - Mock external LLM APIs (`DeepSeek`, `Claude`) and heavy GPU downloads; never touch real user directories or spend cloud quota in tests.
- **Regression Coverage Required:** Every bug fix (especially P0/P1 safety, privacy, or rollback fixes) must include a targeted regression test proving the failure mode is prevented.
- **Mandatory Verification Gates Before Completion:**
  - Backend: `ruff check app tests` and `pytest` (run inside `backend/`).
  - Frontend: `npm run build` (`tsc && vite build`, run inside `frontend/`).
  - Report only checks actually executed after the final edit with observed pass/fail output.
