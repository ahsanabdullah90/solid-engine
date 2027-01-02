# Solid Engine status

Live snapshot of where the project stands. Completed history lives in [`docs/plans/Updates-Completed.md`](docs/plans/Updates-Completed.md) and open work lives in [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md).

Last updated: 2027-01-01 by Claude Sonnet 5.6 (agent), for Ahsan Abdullah.

How we work: [`AGENTS.md`](AGENTS.md). How the app works: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Where each doc lives: [README](README.md#where-things-are).

## Now

- **Phase 1: real-file trial.** The app runs on copies of real files, on both PCs, until a full trial passes with no safety finding ([expansion plan](https://claude.ai/artifact/T7p3SK4Ne6DWtF4m5kMbpb)). Nothing new is built in this phase except fixes and the approved setup items.
- **Phase 3 (app structure):** 3A (module map) and 3B (adapters) are done; 3C (on and off switches) is done; 3D (moving each feature into its own package) is done.
- **Code:** the backend work for 1.0 is merged; `main` at `9cd7060` (PR 228) is the finished commit. Its full checks, the update tests from `5251f77` and `80292b9` and a 30 minute endurance run with made-up files passed on 31 December. Later merges that change only documents do not change the app the PCs get.
- **PCs:** as last reported on 31 December, DESKTOP-3HN7D1V is at `80292b9` and DESKTOP-A3908VN at `5251f77`. Both have to be updated to `9cd7060` before the trial's numbers count.
- **Next:** update both PCs, run the trial scan, then take the baseline numbers with [`tools/baseline`](tools/baseline/README.md). The audit of the whole app and the long endurance run start only when the owner says so. The panels and dashboards are planned with the owner now that the backend work is merged; no screen redesign before that.
- **In progress:** live work is tracked on `python -m tools.agent_board list`; the [Notion table](https://app.notion.com/p/43588f488e2b81b78f24c1e232917a4f) shows only [plan progress](#plan-progress). Open items are in [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md).
- **Audit (2026-12-17):** Priority 1 and 2 core fixes (chunks A–H) and part of Priority 3 (chunk I) are built. The Batch Z final audit ran on 2026-12-27 and its fixes are merged.
- **Agent board:** the `agent-board` branch exists on GitHub (created 2026-12-14) and claim, list and release work. Since 2026-12-29 claims are not mirrored to Notion.
- **Real use:** the app has not been tried end to end with real files yet; Phase 1 does that.
- **CI:** the full checks run once a day on `main` (06:00 Pakistan time) and on demand, not on every push; a commit that already passed is skipped, and a skipped day stays red while its last full run failed; pull requests get only the quick rule check.
- **Checks (full CI, 2026-12-30, [run 52656521299](https://github.com/ahsanabdullah90/solid-engine/actions/runs/52656521299), Linux with a database and Windows):** all pass. Not covered: a live cloud AI call, and the app itself running on the two PCs.
- **DeepSeek:** a computer whose `.env` still sets `DEEPSEEK_MODEL=deepseek-chat` needs it changed to `deepseek-flash` (DeepSeek ended the old name on 2026-07-24). `DEEPSEEK_BASE_URL` must start with `https://`.

## Plan progress

The [ten-phase plan](https://claude.ai/artifact/T7p3SK4Ne6DWtF4m5kMbpb) by step. Notion shows this table and nothing else: change it when a step starts or is finished. Steps in neither column are not started; their names are in [`tools/agent_board/plan.py`](tools/agent_board/plan.py).

| Phase | Done | In progress | Updated |
| --- | --- | --- | --- |
| 1 | 1F | 1A 1B 1D 1E 1G | 2026-12-30 |
| 2 | 2A 2B 2C 2D 2E 2F 2G | | 2026-12-27 |
| 3 | 3A 3B 3C 3D 3E 3F 3G 3H | | 2026-12-29 |
| 4 | 4A 4B 4C 4D 4F 4G | 4E | 2026-12-31 |
| 5 | 5A 5B 5C 5D 5E 5F 5G | | 2026-12-31 |
| 6 | 6A 6B 6C 6D 6E 6F 6H | 6G | 2026-12-31 |
| 7 | 7B 7C 7D 7E 7F 7H | 7A | 2026-12-31 |
| 8 | 8A 8B 8C 8D 8E 8F 8G 8H | | 2026-12-31 |
| 9 | 9A 9B 9C 9D 9E 9G | | 2026-12-31 |
| 10 | 10A 10B 10C 10D | 10G | 2027-01-01 |

## Pipeline & History

- **Open work & next batches:** [`docs/plans/Updates-Planned.md`](docs/plans/Updates-Planned.md) (`Ready` items, owner-blocked items, real-file test run, Rules stage 2).
- **Completed updates (newest first):** [`docs/plans/Updates-Completed.md`](docs/plans/Updates-Completed.md).
- **Per-computer setup (owner, once per PC):** run `python -m tools.machine_setup report` / `list` ([how](docs/SETUP.md#setup-on-each-computer)) — choose a backup folder, add `ANTHROPIC_API_KEY` / `DEEPSEEK_API_KEY` in the app or `.env`, and optionally install restic, rclone, or Local AI.

## Decisions the owner made (keep them)

- **Expansion plan (2026-12-27):**
  - The app is for the owner only. A public release is a later stage, once it is user-tested.
  - The ten-phase plan is approved with phases 1 and 2 fixed; later phases are reviewed at each phase end.
  - Both PCs are updated; one that is off is updated when it is back online. Each PC keeps its own marker in its local clone so the two are not confused.
  - The Phase 1 trial runs on copies from the drive the owner calls "Common F:".
  - Decision records in `docs/adr/` are allowed; the `AGENTS.md` file rule changes in phase 2.
  - Protecting `main` on GitHub is approved but not switched on yet.
  - Cloud upload gets no "upload anyway" button until phase 5.
  - Every feature is built, and each can be turned on or off in the app's settings (built in phase 3). The plan, not the owner, adds that the core safety parts (file catalogue, safe mover, quarantine, privacy gate, spending guard, approvals) get no switch, because [`AGENTS.md` §8](AGENTS.md#8-safety-invariants-never-weaken-these) requires them.
  - Updates install on click, and each one says what it is about.
  - Several moves may be approved in one batch. This is built in phase 8. The owner approved the new wording of safety rule 5 on 2026-12-29: one approval may cover a list of moves, the owner sees each file and its new place and ticks the ones wanted, a file or place changed since is not moved, and each move can be undone.
  - Files stay on their own PC or drive and are never synced; a map shows where everything lives.
  - **Standing approval:** push and merge without asking once the full check and any review have passed. What only the owner approves is listed in [`AGENTS.md`](AGENTS.md#3-doing-the-work). The owner on pushing (2026-12-31): "My approval should not be needed to Push to Github."
- **Sorting:** the middle path.
  - Claude Haiku (`claude-haiku-5-5`) does the cloud work. DeepSeek is only a backup when Haiku is unavailable (2026-12-17; aligned in code in chunk H).
  - Local AI is optional, used only for private files or when the cloud is unavailable, and never auto-sorts.
  - Results are cached, so AI stays cheap.
- **Backups:**
  - **Place:** chosen by the owner on the Backups page. There is no default folder.
  - **restic:** installed through an Install button. Its password is shown once as a recovery key and stored with Windows DPAPI.
  - **Cloud places:** nothing goes to a cloud place unencrypted. Files and the database are sent only inside the encrypted restic repository; without restic nothing is sent. This is the planner's stricter rule (2026-12-27), in place of "private folders are skipped otherwise".
  - **Vault:** shredding is removed. After sealing, the readable original is held 7 days, then the app asks whether to remove it (2026-12-17, audit plan item 13).
- **Database dumps:** the app keeps the newest N copies (setting on the Backups page, default 14, range 1-365). Older copies are deleted permanently, but only after the newest dump is verified. These are the app's own copies, not user files.
- **CI (2026-12-14):** to save GitHub Actions minutes, full CI runs once a day and on demand, and a daily check fixes failures through a pull request.
- **Docs and workflow (2026-12-17):**
  - Docs are the final word: code follows them. One exception: the nightly job times in the docs change to the computer's local time.
  - Branches merge into `main` once the full check passes, and heavy work also after its review.
  - Pushes no longer wait for the owner (replaced on 2026-12-27 by the standing approval above).
- **Audit fixes (2026-12-17):**
  - Images that can't be checked need the owner's OK before going to the cloud.
  - Full paths never go to the cloud.
  - A setting (default on) keeps private-category files local.
  - New folders start local-only.
  - The database moves out of the app folder after a prompt.
  - The app never watches its own folders.
  - Each watched folder gets a signed marker file, so it is recognised under another drive letter.
  - Claude Haiku 5.5 builds the fixes in small batches, Claude Sonnet 5.5 takes any batch Haiku can't finish, and Claude Opus 5.5 audits once at the end.
- **Repository (2026-12-13):** the repo is the source of truth; Notion only mirrors `STATUS.md`. Since 2026-12-29 that is only the plan's phases and numbered steps, from the Plan progress table. The repo must work on any Windows PC or laptop, nothing tied to one computer is committed, and every commit is signed off.
- **Per-computer setup (2026-12-14):** steps done once per computer (`.env`, API keys, backup folder, optional tools) are tracked per computer by `tools.machine_setup`, not in this file. Reports hold only done / missing / unknown, never values.
- **Setup safety (2026-12-26):** the app may pick free ports and write them to `.env` (I3), and may generate the database and Redis passwords on first run (I7). Built 2026-12-27 in phase 1F, on the planner's assignment; an install that already has a database keeps its password.
- **Folders on a new PC (2026-12-31):** the app may take up a watched folder again after showing how well it matches and getting a yes for that folder.
- **Working rules (2026-12-31, version 5 of the project instructions):** heavy work is reviewed by the auditor, the planner plans and directs, and a safety copy is confirmed to open before any change to live data; [`AGENTS.md`](AGENTS.md#3-doing-the-work) has the steps.
- **Leaving an intake folder (2026-12-31):** one checked file at a time may stop being private, after a warning that it could then go to cloud AI and uploads.
- **Sealed files in backups (2027-01-02):** new backups leave out the readable original of a sealed file; the app offers to delete earlier readable copies from the backup place, each time only after a yes.
- **Unchanged safety rules:**
  - No hard deletes of user files: they go to the quarantine.
  - Moves are hash-verified.
  - The owner must approve physical moves.
  - Private files never go to the cloud.
  - Nothing is downloaded without the owner's OK.

## How to run it

- **Windows (any PC or laptop):** install Git, Python 3.12 or 3.11 and Node.js 24 LTS (22.12 or newer also runs), clone the repo, then double-click `SolidEngine.bat`. The first run sets everything up. Details: [`docs/SETUP.md`](docs/SETUP.md).
- **Linux / macOS:** `./start.sh` (native PostgreSQL + Redis without Docker).
- **Checks before a merge:** see [`AGENTS.md`](AGENTS.md#7-checks).
