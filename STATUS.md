# Solid Engine status

The single source of truth for where the project stands. **Every pull request updates this file**
(see [AGENTS.md](AGENTS.md#5-update-statusmd-in-every-pull-request)). Other places, such as the Notion page, only mirror it.

Last updated: 2026-12-21 by Gemini Neon (Medium) (agent), for Ahsan Abdullah.

How we work: [`AGENTS.md`](AGENTS.md). How the app works: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Where each doc lives: [README](README.md#where-things-are).

## Now

- **Code:** `main` is synced with `origin/main` (pushed 2026-12-21) with audit fix chunks A–H and part of chunk I merged (along with the live database move and migrations through `0008_proposal_states`).
- **In progress:** live work is tracked on `python -m tools.agent_board list` and the [Agents at work](https://app.notion.com/p/43588f488e2b81b78f24c1e232917a4f) Notion table. To resume work, pick an open batch from [`docs/plans/2026-12-17-audit-fixes.md#resume-status-2026-12-21`](docs/plans/2026-12-17-audit-fixes.md#resume-status-2026-12-21), then run Batch Z and the real-file test run (see Planned).
- **Audit (2026-12-17):** Priority 1 and 2 core fixes (chunks A–H) and part of Priority 3 (chunk I) are built. Remaining partial items and the Batch Z final audit are listed under Known gaps / Next; finish Batch Z before relying on the app for real files.
- **Agent board:** the `agent-board` branch exists on GitHub (created 2026-12-14) and claim, list and release work. The Notion mirror works and has done since 2026-12-14.
- **Real use:** the app has not been tried end to end with real files yet. The owner chose automated checks only while the modules were being built.
- **CI:** the full checks run once a day on `main` (06:00 Pakistan time) and on demand, not on every push; pull requests get only the quick rule check. A daily check reads the run and opens a fix pull request when it fails.
- **Checks (last run on `main`, 2026-12-21):** all pass.
  - `check_pr_rules.py --base origin/main`: ok (sign-off, `STATUS.md`, nothing machine-specific).
  - `tools` and `tests`: ruff clean (`22` files formatted), pytest `36 passed`.
  - Backend: ruff clean (`154` files formatted), wiring check passed (13 core routes, 20 tables, 11 LangGraph nodes), `run_all_checks.py` pytest `452 passed, 29 skipped`.
  - Database tests (`RUN_DB_TESTS=1`), Alembic check, and live end-to-end test: not re-run in this docs pass (last run after Step 9: 386 passed / 3 skipped, no new operations, 1 passed).
  - Frontend: typecheck clean, `38` tests pass (10 files), build clean. *(Note: local `node_modules` still has `vitest 2.1.9` / `vite 5.4.21` while `frontend/package.json` specifies `^5.1.2` / `^6.4.6`; run `npm ci` when ready to align.)*

## Built

Newest first. Rows are never removed. Date is the day the work was finished.

| Date | What | Branch |
| --- | --- | --- |
| 2026-12-21 | Planning docs updated for clean agent resume: added `Resume status (2026-12-21)` and chunk `Status` column to `docs/plans/2026-12-17-audit-fixes.md`, updated `docs/plans/2026-12-16-merge-lock-and-ci-tests.md` status (`ML-1`–`ML-4`/`ML-7` merged, `ML-5` obsolete, `ML-6` parked), and updated `STATUS.md` resume pointers | `docs/update-plans-for-resume` |
| 2026-12-21 | Documentation synced with merged chunks A–I: updated `STATUS.md` (Now, Planned, Known gaps, sorting decision, fresh 2026-12-21 check results), `docs/ARCHITECTURE.md` backend test file count (`55`), and `docs/plans/2026-12-17-audit-fixes.md` status; released stale `agent-board` claims for merged branches `fix/H-docs-alignment` and `ops/d4-move-database` | `docs/sync-status-2026-12-21` |
| 2026-12-21 | Chunk I (priority 3), partly: no more than 2 cloud requests at once per process (spend-cap overshoot is now small; a full reservation before each call is not built); daily jobs missed while the PC was off run after it starts (hourly check); resolved incidents older than 90 days deleted nightly; installs pinned with `backend/constraints.txt` and `npm ci`; the API-key storage note in SETUP is now accurate. Not built: I3 (port ownership and port settings) and I7 (generated database and Redis passwords) — both need the owner's decision; I5 (long paths, locked files); thumbnail and checkpoint cleanup | `fix/I-priority3` |
| 2026-12-21 | Chunk H (docs alignment): sorting asks Claude Haiku first, DeepSeek only as a backup (code, tests and docs); the old RTX alias and hardware names removed from code, tests and live docs (history stays frozen); Node 22.12+ in `engines` and a launcher warning; Windows 10/11 in SETUP; ARCHITECTURE lists corrected to the code (20 tables, 54 test files, 8 migrations, live events, ignore list, local-time nightly jobs) | `fix/H-docs-alignment` |
| 2026-12-21 | Chunk G (approvals): a move is re-checked before it runs (file changed or gone → `OUT_OF_DATE`, nothing moved; a proposal from before this change also asks again); a typed destination must be inside a watched or project folder; a new proposal for a file expires the older open one; open approvals expire after 30 days; "Sort again" on the Inbox. Migration `0008_proposal_states`, applied to the live database after a verified safety dump (`solid_engine_2026-12-21_073827.dump`) | `fix/G1-proposal-states` |
| 2026-12-21 | Batch F7: a watched folder whose drive letter changed is found by its signed marker; the Dashboard offers "Update to …" (never automatic). The move takes a verified database dump first and updates the folder and its file paths in one transaction; nothing changes unless the marker matches. Not yet: matching by volume serial, and the Online-only label on screens | `fix/F7-relocate-root` |
| 2026-12-21 | Database and Redis data moved (owner's OK) to `Desktop/Active Work/Test/SolidEngine-Database` (`DATA_DIR` in `.env`). The folder already held 22 working files, so the move used an empty subfolder and touched none of them. Safety dump taken first and verified. Old copy kept as `.solid_runtime/pgdata.moved-2026-12-21`: delete it after the app runs well | `ops/d4-move-database` |
| 2026-12-21 | Live database migrated to head (`0007_cloud_send_proposal`) with owner's OK. It was at `0002`: migrations `0003`-`0006` (additive: text source, transcript queue, embedding model, workload control) ran too, because `0007` cannot run alone. Verified safety dump before: `.solid_runtime/db_snapshots/solid_engine_2026-12-21_054747.dump` | `ops/migrate-0007` |
| 2026-12-21 | Batch F4-F6: cloud placeholder (online-only) files are listed, never opened, and backups skip them (robocopy `/XA:O`); each folder gets a signed `.solid_root` marker on its first scan, and a folder whose marker is missing or wrong is not scanned. Not yet: re-pointing a folder after a drive-letter change (F7, needs the owner's OK), and the Online-only label in the screens | `fix/F4-online-only` |
| 2026-12-17 | Batch F2-F3: a watched folder must exist and may not hold or sit inside the app, its database, models or backup place (422); the app's own folders are always ignored by the scanner and watcher. Not yet: pausing such a folder found at startup | `fix/F23-folder-guard` |
| 2026-12-17 | Batch F1: new watched folders start local-only (no cloud until switched off); a folder inside OneDrive, Dropbox or Google Drive shows a warning on the Dashboard (its quarantine and vault sync too) | `fix/F1-folder-defaults` |
| 2026-12-17 | Batch E1-E4 (partly): purge refuses files younger than 30 days, files outside their own folder's quarantine and cloud-offloaded files; a file already gone is logged Missing; preview with only-copy warnings before any purge; backups include the quarantine (setting, default on); sealing checks the sealed copy opens back to the original before the original is moved. Not yet built: E4's "hold 7 days, then ask to remove the readable copy" prompt, and the live cloud re-check for cloud offloads | `fix/E1-purge-guards` |
| 2026-12-17 | Batch D3-D5 (built, not run on live data): restore check into a throwaway database (`restore-check`), also part of the backup restore drill; `move-data` command (safety dump, verified copy, old copy kept) that runs only with the owner's OK; Dashboard card when the database is inside the app or a cloud folder; launcher warning for a cloud-synced app folder | `fix/D3-restore` |
| 2026-12-17 | Batch D2: with no backup folder chosen, the nightly backup still makes a verified database dump beside the database (same disk, newest copies kept); files are still not copied | `fix/D2-db-safety-copy` |
| 2026-12-17 | Batch D1: setting `DATA_DIR` (default empty = unchanged) moves the database and Redis data folders; stop script no longer looks only in the old folder. Nothing is moved yet | `fix/D1-data-dir` |
| 2026-12-17 | Batch C3: outage counting for PostgreSQL, Redis and GPU OCR; one incident when a dependency keeps failing, one when it recovers to normal (the next failure can raise a new one). Breakers do not yet stop work | `fix/C3-outage-breakers` |
| 2026-12-17 | Batch C2: stale-asset sweep every 30 minutes: a file stuck in NEW or INDEXED for 2 hours is re-queued once, then marked ERROR with a `STALE_ASSET` incident. Listed-only files and files waiting for OCR or transcripts are skipped | `fix/C2-stale-sweep` |
| 2026-12-17 | Batch C1: a failed queued job (ingest, extract, classify) is retried after 30 s and 2 min; on the third failure the asset goes to ERROR with one incident. Before, a failure ended the job at once | `fix/C1-job-retry` |
| 2026-12-17 | Batch B3: the live-events feed refuses a connection from any site other than the Control Center (it carries file paths). The FastAPI version bound is left as is: the B2 header check covers the reason it was raised for | `fix/B3-ws-origin` |
| 2026-12-17 | Batch B2: the local API serves only `localhost` and `127.0.0.1` (blocks DNS rebinding), and refuses change requests that lack `X-Solid-Request` (403); CORS adds `127.0.0.1:5173`. Test clients now use `localhost` and send the header | `fix/B2-api-guard` |
| 2026-12-17 | Batch B1: every change request from the Control Center carries `X-Solid-Request: 1` (added once for all requests); the API does not check it yet (batch B2) | `fix/B1-request-header` |
| 2026-12-17 | Batch A10: privacy rules written into the engineering standards (one privacy rule, file-name-only payloads, unreadable images wait for consent) | `fix/A10-privacy-docs` |
| 2026-12-17 | Batch A9: Inbox "Needs your OK: send to Claude?" list with thumbnails and the three choices; "Private categories" switch on the AI & GPU Pipeline page. Rail badge and toast for the notification not yet wired | `fix/A9-cloud-consent-ui` |
| 2026-12-17 | Batch A8: the "needs your OK" decision endpoint: Send (sorting re-queued), Keep on this computer (never asked again), Always keep this folder local (folder set local-only); batch decide supports it too | `fix/A8-cloud-consent-decide` |
| 2026-12-17 | Batch A7: an image whose readable text is under 40 characters is kept local and gets one `CLOUD_SEND` proposal ("needs your OK"); one `CLOUD_CONSENT_NEEDED` notification per 10 minutes; duplicates and expiry skip the cloud for such images too. Approving the proposal (A8) is not wired yet | `fix/A7-cloud-consent` |
| 2026-12-17 | Batch A6: migration `0007` adds the `CLOUD_SEND` proposal type (for the owner's "send this to Claude?" choice); applied offline only, not yet run on a live database | `fix/A6-cloud-send-enum` |
| 2026-12-17 | Batch A5: project chat confirmed on the shared privacy rule (full-text check, sensitive categories private even with the setting off); regression tests added, no behaviour change | `fix/A5-chat-privacy` |
| 2026-12-17 | Batch A3b: sorting treats a file linked to a sensitive category as private (while the setting is on), closing the gap left in A3; merge lock while pushes are off is the local claim (AGENTS.md section 3) | `fix/A3b-sorting-category` |
| 2026-12-17 | Batch A4: duplicate comparison and expiry detection use the same privacy rule (full text; file linked to a sensitive category stays local while the setting is on); duplicate payloads send file name only | `fix/A4-dup-expiry-privacy` |
| 2026-12-17 | Batch A3: sorting checks the whole text for sensitive words (no 2000-character cut); DeepSeek and Claude requests send the file name only, never the folder path | `fix/A3-classify-privacy` |
| 2026-12-17 | Batch A2: setting "private categories stay on this computer" (`PRIVATE_CATEGORIES_STAY_LOCAL`, default on), editable in the app settings; not yet used by the sorting code (batches A3-A5) | `fix/A2-private-categories-setting` |
| 2026-12-17 | Batch A1: shared privacy helper (`services/privacy.py`): sensitive words checked over the full text, cloud payloads use the file name only with the user name removed; not yet used by the cloud calls (batches A3-A5) | `fix/A1-privacy-helper` |
| 2026-12-17 | Audit fix plan split into small batches for Claude Haiku 5.5 workers, with one final audit (batch Z) after all are merged; building not started | `audit-haiku-batches` |
| 2026-12-17 | Audit plan decisions recorded (vault hold-then-ask, DeepSeek as backup only, nightly times in local time, agent-board pushes allowed); building not started | `audit-decisions` |
| 2026-12-17 | Code audit and fix plan ([`docs/plans/2026-12-17-audit-fixes.md`](docs/plans/2026-12-17-audit-fixes.md)); AGENTS.md: docs are the final word, branches merge into `main` automatically after the full check, pushes need the owner's OK, new privacy and "never watch itself" safety rules | `audit-fix-plan` |
| 2026-12-16 | Lint and format fixes in `tools/trial_copy` and its tests (DTZ005 time zone; same local-time folder name; formatting only), so `ruff check tools tests` is clean | `claude/project-thread-dnzv1m` |
| 2026-12-16 | AGENTS.md section 4: sign-off fix no longer suggests a rebase (matches "never rebase or force-push") | `signoff-no-rebase` |
| 2026-12-16 | AGENTS.md updated: full-check commands for `tools/` and `tests/`, merge through the merge lock with merge commits, no rebase or force-push, claims name the thread, sign-off names the real model; one root `ruff.toml` so the whole repo uses the backend's lint rules (`tools/` and `tests/` reformatted, no behaviour change); frozen plan copy refreshed | `agents-md-full-check` |
| 2026-12-16 | CI now also runs the top-level `tests/` folder (agent board, trial copy, machine setup) on Linux and Windows | `ci-tools-tests` |
| 2026-12-16 | Merge lock on the agent board (`python -m tools.agent_board merge-lock take/beat/release/status/takeover`), so only one agent merges into `main` at a time; plan [`docs/plans/2026-12-16-merge-lock-and-ci-tests.md`](docs/plans/2026-12-16-merge-lock-and-ci-tests.md) | `claude/project-thread-xostp0` |
| 2026-12-16 | Real-file test run plan, trial-copy tool (copies a sample of real files to a trial folder, originals untouched) and findings template | `claude/project-thread-ugdgbf` |
| 2026-12-14 | Per-computer setup checklist (`python -m tools.machine_setup`): each computer shares done / missing for its setup steps on the `machine-setup` branch, so STATUS.md and Notion stop disagreeing about them | `claude/project-thread-3qnfga` |
| 2026-12-14 | CI runs once a day and on demand instead of on every push and PR, to save Actions minutes; PRs keep the quick rule check | `claude/project-thread-lfa0w2` |
| 2026-12-14 | Agent board git hooks marked executable so they run on Linux/macOS; `agent-board` branch created on GitHub | `claude/project-thread-fs0vb6` |
| 2026-12-14 | Live multi-agent board CLI, git hooks, and Notion mirror (agent-board) | `feat/agent-board` |
| 2026-12-13 | In-app encrypted API Keys setup and zero-cost live connection test UI | `in-app-api-keys` |
| 2026-12-13 | Upgrade Vite (6.4.6) and Vitest (5.1.2) to clear dev-only npm advisories (0 vulnerabilities) | `upgrade-vite-vitest` |
| 2026-12-13 | Fix a test that failed with local AI switched off (red CI on `main` after Sequence 28) | `claude/project-thread-buu5o1` |
| 2026-12-13 | Docs reorganised so each has one job (AGENTS.md, SETUP.md, ARCHITECTURE.md, ENGINEERING.md, frozen history/); one GitHub sync procedure for agents | `claude/project-thread-buu5o1` |
| 2026-12-13 | Native Docker-free runtime, self-detecting setup guide and optional NVIDIA GPU add-on | `native-setup-autodetect` |
| 2026-12-13 | Any-PC portability and hardware-agnostic cleanup | `any-pc-portability` |
| 2026-12-13 | Repo rules: STATUS.md, machine-independent setup, Windows line endings, signed-off commits checked by CI | `claude/project-thread-buu5o1` |
| 2026-12-13 | Handover snapshot of the project | `add-handover` |
| 2026-12-13 | Backups leave out skipped subfolders; only one backup runs at a time across app and worker | `fix-backup-gaps` |
| 2026-12-13 | Step 9: adaptive backups, vault and cloud sync | `step9-backups` |
| 2026-12-13 | Step 8: expiry dates and reminders | `step8-expiry` |
| 2026-12-13 | Step 7: project chat (private files never go to the cloud) | `step7-chat` |
| 2026-12-13 | Step 6: duplicates | `step6-duplicates` |
| 2026-12-13 | Step 5: sorting with Claude Haiku, optional local AI for private files | `step5-sorting` |
| 2026-12-13 | Workload control (schedule, approval mode, busy-computer guard) | `workload-control` |
| 2026-12-13 | Step 4: smart search on the processor | `smart-search` |
| 2026-12-13 | AI models kept inside the app folder | `models-in-app-folder` |
| 2026-12-13 | Step 3: audio and video transcripts | `transcripts` |
| 2026-12-12 | Step 2: reading scans, including older scans | `reading-files`, `read-older-scans` |
| 2026-12-12 | Step 1: system check that picks each module's level | `system-check` |
| 2026-12-12 | Stop button on the dashboard | `stop-button` |
| 2026-12-12 | Desktop shortcut with the app logo | `desktop-shortcut` |
| 2026-12-12 | Safer sorting rules | `safer-rules` |
| 2026-12-12 | Processor-only and cloud mode (no NVIDIA graphics needed) | `cpu-cloud-mode` |
| 2026-12-12 | Removing a watched folder safely | `folder-removal` |
| 2026-12-12 | Runs without Docker (local PostgreSQL + pgvector and Redis) | `no-docker` |
| 2026-12-12 | Test isolation, launcher runs database migrations, screen workflow tests | Sequence 09 |
| 2026-12-12 | Tester agent for Claude Code | `tester-agent` |
| 2026-12-11 | New Control Center screens | `ui-reference-v2` |
| 2026-12-11 | Database migrations (Alembic), route tests, CI workflow | Sequence 07 |
| 2026-12-11 | Baseline: watcher, duplicates, safe mover, search, AI routing, Control Center | Sequences 01-06 |

## Planned

### Next

1. **P3-4 personal setup (needs the owner), once on each computer:** these steps stay on each computer, so this file
   does not say which computers have done them. `python -m tools.machine_setup report` on a computer records it, and
   `python -m tools.machine_setup list` (or the Notion page) shows every computer ([how](docs/SETUP.md#setup-on-each-computer)).
   - Choose a backup folder on the Backups page. Backups stay off until one is chosen.
   - Add API keys (`ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`) in the app (**AI & GPU Pipeline** page) or in `.env`.
   - Optionally use the Install buttons for restic, rclone or Local AI. Each one asks before downloading.
2. **Audit fixes — remaining items & final audit** ([plan](docs/plans/2026-12-17-audit-fixes.md)): chunks A–H and part of I are built and merged on local `main`. Remaining:
   - Partial gaps from E–G (see Known gaps below).
   - Chunk I items not yet built: `I3` (port ownership and port settings — needs owner decision), `I7` (generated database and Redis passwords — needs owner decision), `I5` (long paths, locked files), full spend-cap reservation before each call, and thumbnail/checkpoint cleanup.
   - Batch Z final audit (Claude Opus 5.5) across all merged fixes before the real-file test run.
3. **Real-file test run** (owner chose it first, 2026-12-16; now after Priority 1 of the audit fixes): follow [`docs/plans/2026-12-16-real-file-test-run.md`](docs/plans/2026-12-16-real-file-test-run.md). `python -m tools.trial_copy` makes the trial folder; findings go to `.local/trial-findings.md`, then become issues or Known gaps.
4. **Rules, stage 2** (not started, waits for the test run): suggest rules from similar file content, suggest-only at first. It needs the smart-search add-on, so ask before downloading.

### Known gaps

Audit items 1–13 core fixes are built (chunks A–H, part of I); remaining open items from [the plan](docs/plans/2026-12-17-audit-fixes.md):

- **Item 1 (consent UI):** rail badge and toast for `CLOUD_CONSENT_NEEDED` are not yet wired (the Inbox list and decisions work).
- **Item 6 (folders):** pausing an unsafe existing watched folder found at startup is not yet built (new adds are refused).
- **Item 8 (jobs):** circuit breakers count outages and record incidents, but do not yet stop work while open.
- **Item 10–11 (folders):** matching a relocated folder by volume serial and the Online-only label on screens are not yet built.
- **Item 12 (quarantine):** live cloud checksum re-check for cloud-offloaded files before purge is not yet built.
- **Item 13 (vault):** the "hold 7 days, then ask to remove the readable copy" prompt is not yet built (decrypt round-trip check is built).
- **Priority 3 (chunk I):** full spend-cap reservation before each call, `I3` (port ownership/settings), `I5` (long paths/locked files), `I7` (generated DB/Redis passwords), and thumbnail/checkpoint cleanup are not yet built.
- **Pending verification:** Batch Z final audit and the real-file test run have not been done yet.

### Decisions the owner made (keep them)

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
- **Per-computer setup (2026-12-14):** steps done once per computer (`.env`, API keys, backup folder, optional tools)
  are tracked per computer by `tools.machine_setup`, not in this file. Reports hold only done / missing / unknown, never values.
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
