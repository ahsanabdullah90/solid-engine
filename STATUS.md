# Solid Engine status

Live snapshot of where the project stands. Completed history lives in [`docs/plans/Updates-Completed.md`](docs/plans/Updates-Completed.md) and open work lives in [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md).

Last updated: 2026-12-21 by Gemini Neon (Medium) (agent), for Ahsan Abdullah.

How we work: [`AGENTS.md`](AGENTS.md). How the app works: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Where each doc lives: [README](README.md#where-things-are).

## Now

- **Code:** `main` is synced with `origin/main` (pushed 2026-12-21) with audit fix chunks A–H and part of chunk I merged (along with the live database move and migrations through `0008_proposal_states`).
- **In progress:** live work is tracked on `python -m tools.agent_board list` and the [Agents at work](https://app.notion.com/p/43588f488e2b81b78f24c1e232917a4f) Notion table. To resume work, pick an open item from [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md), then run Batch Z and the real-file test run.
- **Audit (2026-12-17):** Priority 1 and 2 core fixes (chunks A–H) and part of Priority 3 (chunk I) are built. Remaining partial items and Batch Z final audit are in [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md); finish Batch Z before relying on the app for real files.
- **Leftover fixes (2026-12-21):** A9-rem, C3-rem, E2-rem, E4-rem, F2-rem and F4/F7-rem are done and merged locally (not pushed). F4/F7-rem could not be claimed: GitHub was unreachable, so it was committed without a claim, as the rules say.
- **Agent board:** the `agent-board` branch exists on GitHub (created 2026-12-14) and claim, list and release work. The Notion mirror works and has done since 2026-12-14.
- **Real use:** the app has not been tried end to end with real files yet. The owner chose automated checks only while the modules were being built.
- **CI:** the full checks run once a day on `main` (06:00 Pakistan time) and on demand, not on every push; pull requests get only the quick rule check.
- **Checks (last run on `main`, 2026-12-21):** all pass.
  - `check_pr_rules.py --base origin/main`: ok.
  - `tools` and `tests`: ruff clean (`23` files formatted), pytest `36 passed` (full suite) / `9 passed` (`trial_copy`).
  - Backend: ruff clean (`154` files formatted), wiring check passed (13 core routes, 20 tables, 11 LangGraph nodes), `run_all_checks.py` pytest `452 passed, 29 skipped`.
  - Database tests (`RUN_DB_TESTS=1`), Alembic check, and live end-to-end test: not re-run in this docs pass (last run after Step 9: 386 passed / 3 skipped, no new operations, 1 passed).
  - Frontend: typecheck clean, `38` tests pass (10 files), build clean. *(Note: local `node_modules` still has `vitest 2.1.9` / `vite 5.4.21` while `frontend/package.json` specifies `^5.1.2` / `^6.4.6`; run `npm ci` when ready to align.)*

## Pipeline & History

- **Open work & next batches:** [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md) (`Ready` items, owner-blocked items, real-file test run, Rules stage 2).
- **Completed updates (newest first):** [`docs/plans/Updates-Completed.md`](docs/plans/Updates-Completed.md).
- **Per-computer setup (owner, once per PC):** run `python -m tools.machine_setup report` / `list` ([how](docs/SETUP.md#setup-on-each-computer)) — choose a backup folder, add `ANTHROPIC_API_KEY` / `DEEPSEEK_API_KEY` in the app or `.env`, and optionally install restic, rclone, or Local AI.

## Decisions the owner made (keep them)

- **Sorting:** the middle path.
  - Claude Haiku (`claude-haiku-5-5`) does the cloud work. DeepSeek is only a backup when Haiku is unavailable (2026-12-17; aligned in code in chunk H).
  - Local AI is optional, used only for private files or when the cloud is unavailable, and never auto-sorts.
  - Results are cached, so AI stays cheap.
- **Backups:**
  - **Place:** chosen by the owner on the Backups page. There is no default folder.
  - **restic:** installed through an Install button. Its password is shown once as a recovery key and stored with Windows DPAPI.
  - **Private folders:** go to a cloud place only inside encrypted restic; otherwise they are skipped.
  - **Vault:** shredding is removed. After sealing, the readable original is held 7 days, then the app asks whether to remove it (2026-12-17, audit plan item 13).
- **Database dumps:** the app keeps the newest N copies (setting on the Backups page, default 14, range 1-365). Older copies are deleted permanently, but only after the newest dump is verified. These are the app's own copies, not user files.
- **CI (2026-12-14):** to save GitHub Actions minutes, full CI runs once a day and on demand, and a daily check fixes failures through a pull request.
- **Docs and workflow (2026-12-17):**
  - Docs are the final word: code follows them. One exception: the nightly job times in the docs change to the computer's local time.
  - Branches merge into `main` automatically once the full check passes.
  - Nothing is pushed to GitHub without the owner's OK, except agent-board claims, heartbeats, releases and the merge lock.
- **Audit fixes (2026-12-17):**
  - Images that can't be checked need the owner's OK before going to the cloud.
  - Full paths never go to the cloud.
  - A setting (default on) keeps private-category files local.
  - New folders start local-only.
  - The database moves out of the app folder after a prompt.
  - The app never watches its own folders.
  - Each watched folder gets a signed marker file, so it is recognised under another drive letter.
  - Claude Haiku 5.5 builds the fixes in small batches, Claude Sonnet 5.5 takes any batch Haiku can't finish, and Claude Opus 5.5 audits once at the end.
- **Repository (2026-12-13):** the repo is the source of truth; Notion only mirrors `STATUS.md`. The repo must work on any Windows PC or laptop, nothing tied to one computer is committed, and every commit is signed off.
- **Per-computer setup (2026-12-14):** steps done once per computer (`.env`, API keys, backup folder, optional tools) are tracked per computer by `tools.machine_setup`, not in this file. Reports hold only done / missing / unknown, never values.
- **Unchanged safety rules:**
  - No hard deletes of user files: they go to the quarantine.
  - Moves are hash-verified.
  - The owner must approve physical moves.
  - Private files never go to the cloud.
  - Nothing is downloaded without the owner's OK.

## How to run it

- **Windows (any PC or laptop):** install Git, Python 3.11+ and Node.js 22 LTS, clone the repo, then double-click `SolidEngine.bat`. The first run sets everything up. Details: [`docs/SETUP.md`](docs/SETUP.md).
- **Linux / macOS:** `./start.sh` (native PostgreSQL + Redis without Docker).
- **Checks before a merge:** see [`AGENTS.md`](AGENTS.md#7-checks).
