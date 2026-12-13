# Handover: Solid Engine v2

Snapshot of where the project stands, for the next person or agent. Written 2026-12-13.
For full detail, read [`docs/PLANNED_UPGRADES.md`](docs/PLANNED_UPGRADES.md) (the resume log), [`AGENTS.md`](AGENTS.md) (product and safety rules) and [`docs/ARCHITECTURE_AND_GUIDE.md`](docs/ARCHITECTURE_AND_GUIDE.md) (API, database, settings).

## 1. Where things stand

- **Code:** everything is merged on `main`. The working tree is clean and there are no other branches or worktrees. `main` is ahead of GitHub and has **not been pushed**. The owner pushes.
- **Built:** all nine adaptive modules (Steps 1-9) are done. Each module picks the best level the computer allows and falls back instead of failing:
  1. System check: decides each module's level.
  2. Reading scans.
  3. Audio and video.
  4. Search.
  5. Sorting: Claude Haiku, plus optional local AI for private files. Local AI never auto-sorts.
  6. Duplicates.
  7. Project chat: private files never go to the cloud.
  8. Expiry dates and reminders.
  9. Backups, vault and cloud sync.
- **Last fixes (Step 9 follow-up):**
  - Subfolders set to "skip" or "list only" are now left out of backups.
  - Only one backup runs at a time across the app and the background worker (Redis key `solid_engine:backup:running`).
- **Checks (last run on `main`):** all pass.
  - ruff: clean (`129` files formatted).
  - Database tests (last run after Step 9): 386 passed, 3 skipped.
  - Alembic (last run after Step 9): no new operations.
  - Live end-to-end test (last run after Step 9): 1 passed.
  - `run_all_checks`: 363 passed, 30 skipped.
  - Frontend: typecheck clean, 31 tests pass, build clean.
- **Real use:** the app has not been tried end to end with real files yet. The owner chose automated checks only while the modules were being built.

## 2. What is next

1. **P3-4 personal setup (needs the owner):**
   - Choose a backup folder on the Backups page. Backups stay off until one is chosen.
   - Add API keys (`ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`) to `.env`.
   - Optionally use the Install buttons for restic, rclone or Local AI. Each one asks before downloading.
2. **Real testing of the app** now that all modules exist. Start it with `SolidEngine.bat` (see [`docs/LAUNCHER_GUIDE.md`](docs/LAUNCHER_GUIDE.md)).
3. **Rules, stage 2** (not started): suggest rules from similar file content, suggest-only at first. It needs the smart-search add-on, so ask before downloading.

## 3. This computer

- **Hardware:** Windows 11, Ryzen 7 PRO 5850U, 15.3 GB RAM, AMD graphics. There is no NVIDIA GPU, so GPU-only features run at the processor level.
- **Not installed:** Ollama, restic, rclone. No API keys are set yet.
- **Database:** runs natively without Docker via `pgserver` (PostgreSQL 16 + pgvector) in `.solid_runtime/`. Start and stop it from `backend/` with `python scripts/local_services.py start|stop`.
- **Last manual database backup** (before workload control): `.solid_cache/db_snapshots/solid_engine_2026-12-13_103431.dump`. It is git-ignored and stays on this PC only.

## 4. Decisions the owner made (keep them)

- **Sorting:** the middle path.
  - Claude Haiku (`claude-haiku-5-5`) does the cloud work.
  - Local AI is optional, used only for private files or when the cloud is unavailable, and never auto-sorts.
  - Results are cached, so AI stays cheap.
- **Backups:**
  - **Place:** chosen by the owner on the Backups page. There is no default folder.
  - **restic:** installed through an Install button. Its password is shown once as a recovery key and stored with Windows DPAPI.
  - **Private folders:** go to a cloud place only inside encrypted restic; otherwise they are skipped.
  - **Vault:** shredding is removed.
- **Database dumps:** the app keeps the newest N copies (setting on the Backups page, default 14, range 1-365). Older copies are deleted permanently, but only after the newest dump is verified. These are the app's own copies, not user files.
- **Unchanged safety rules:**
  - No hard deletes of user files: they go to the quarantine.
  - Moves are hash-verified.
  - The owner must approve physical moves.
  - Private files never go to the cloud.
  - Nothing is downloaded without the owner's OK.

## 5. How to work here

- **Rules:** follow the workspace `CLAUDE.md` (one folder up) and [`AGENTS.md`](AGENTS.md).
  - Work on a branch and run the full check.
  - Merge into `main` with `--no-ff`, then delete the branch.
  - Never push.
  - Update the docs in the same commit.
  - Ask before new features, new dependencies, paid APIs or changes to live data.
- **Full check:** run from `backend/` with the venv `.\.venv\Scripts\python.exe`.
  1. `ruff check app tests scripts` and `ruff format --check app tests scripts`.
  2. Start services: `python scripts/local_services.py start`.
  3. Database tests: `RUN_DB_TESTS=1 pytest -q` against a database whose name contains `test` (for example `solid_engine_test`).
  4. Migration check: on a fresh `*_e2e_test` database, run `alembic upgrade head`, then `alembic check`.
  5. Live end-to-end test: `RUN_LIVE_E2E=1 pytest -q tests/test_e2e_pipeline.py`.
  6. Remove the two test databases and stop services.
  7. `python -u scripts/run_all_checks.py`.
  8. In `frontend/`: `npm.cmd run typecheck`, `npm.cmd test`, `npm.cmd run build`.
- **Plans:** the plan for each step is in [`docs/plans/`](docs/plans/). Update the counts in `docs/PLANNED_UPGRADES.md` after every merge.
- **Known gaps:**
  - Dev-only npm advisories remain in `vite@5` and `vitest@2`. Fixing them needs a Vite major upgrade, which needs the owner's OK.
