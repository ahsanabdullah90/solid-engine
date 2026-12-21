# Audit fixes: privacy, data safety, security, robustness, docs

**Goal:** fix what a code audit (2026-12-17) found, so the app is safe to run on real files. Builds come before the
[real-file test run](2026-12-16-real-file-test-run.md).

**How this plan was made:** the docs were read first, and each suspected gap was then checked in the code (read-only,
file and line evidence). Only confirmed or partly confirmed problems are listed. Things the audit cleared are under
[Cleared](#cleared-not-a-problem).

**Rule from the owner (2026-12-17): docs are the final word.** Where the docs and the code disagree about *behaviour*,
the code changes to match the docs. Lists that only describe the code (tables, events, test files, folder tree) are
corrected in the docs. Every chunk updates `docs/ARCHITECTURE.md` / `docs/SETUP.md` for what it changes, in the same
commit.

Owner decisions per item are quoted as **Owner:**. All open questions were decided on 2026-12-17 (see
[Owner decisions](#owner-decisions-2026-12-17)). **Status:** chunks A–H built, chunk I partly built (merged on local `main`); partial gaps and batch Z final audit remain — see [`STATUS.md`](../../STATUS.md).

---

## Priority 1: private data and data loss

### 1. Private photos can reach Claude

**Found:** `detect_sensitivity()` (`backend/app/graph/nodes.py:51-56`) reads the path, name and the first 2000 characters of
extracted text. A photo with no OCR text, or text without the English keywords (an ID card's MRZ line, Urdu text), is not
flagged and is sent to Claude vision (`nodes.py:257`, `llm_clients.py:101-146`). Classification sends up to 4000
characters, duplicates 3000, expiry 6000, but only 2000 are checked.

**Owner:** create a notification and ask before sending.

**Fix:**
- New shared module `backend/app/services/privacy.py` with one function every cloud path calls (classification,
  duplicate comparison, expiry, chat). It checks the whole text that would be sent, not the first 2000 characters.
- A file is **unverified** when it is an image or scan and OCR found no text, or too little text to judge
  (setting `CLOUD_CONSENT_MIN_TEXT_CHARS`, default 40). Unverified files never go to the cloud on their own.
- For an unverified file the app runs the local path (local AI or quick guess) and adds a **"Needs your OK"** item:
  "N photos could not be checked for private content. Send them to Claude?" with thumbnails and three buttons:
  **Send**, **Keep on this computer**, **Always keep this folder on this computer** (sets `local_only`).
- Delivery: a badge on the rail, a live toast (`CLOUD_CONSENT_NEEDED` event) and a list on **Inbox & Smart Rules**.
  Items are grouped so a batch of 200 photos is one notification, not 200.
- Storage: a new `ActionType.CLOUD_SEND` proposal (additive Alembic migration, enum value only). Approving it re-runs
  classification with consent recorded on the proposal; nothing is sent before approval.
- Tests: an image with empty OCR text is never sent without an approved proposal; a keyword at character 2500 is caught.

### 2. Full file paths go to the cloud

**Found:** every cloud call sends the full path (`llm_clients.py:66-71,150-156`, `duplicate_compare.py:157-163`), which
includes the Windows user name and folder names.

**Owner:** it does not go to the cloud.

**Fix:** `privacy.py` builds the cloud payload: file name only (no folders), with the user name scrubbed if it appears in
the name. Applies to classification, duplicates and expiry. A test asserts no payload contains a path separator or the
watched-root path.

### 3. Files in private categories are not treated as private (except in chat)

**Found:** a file linked to a sensitive category (Finance, Identity, Health, `is_sensitive=True`) is private in chat
(`project_rag.py:159-181`) but not in classification, duplicates or expiry (`nodes.py:161`, `duplicate_compare.py`,
`expiry_tracker.py:419-423`).

**Owner:** explain the fix; it needs an on/off setting.

**How it works:**
- Move chat's category check into `privacy.py` so every cloud path uses the same rule: a file is private if it is
  linked (by a rule, AI or you) to a category marked sensitive, or to any child of one.
- Setting **"Files in private categories stay on this computer"** (`PRIVATE_CATEGORIES_STAY_LOCAL`, default **on**),
  stored in `app_settings`, switched on the **AI & GPU Pipeline** page next to the spend cap.
- When on: once a file is linked to Finance/Identity/Health, re-sorting, duplicate comparison and expiry use local
  methods only. When off: only `local_only` folders and the sensitive-word check apply (today's behaviour outside chat).
- Chat keeps its stricter rule in both cases (it already treats sensitive categories as private).

### 4. New folders allow the cloud by default

**Found:** `local_only` defaults to `False` (`api/schemas.py:27`, `db/models.py:104`, `DashboardPage.tsx:207`). Nothing
warns when a watched folder, its quarantine or its vault is inside OneDrive, Dropbox or Google Drive (`routes.py:75-99`).

**Owner:** fix this.

**Fix:**
- New folders start with **Local only on** (schema, model default, form). The owner switches it off per folder to allow
  cloud AI. Existing folders are not changed.
- On add (and on the folder list) the app checks the path against the detected sync folders
  (`backup_runner.detect_cloud_sync_folders`) and shows a warning: "This folder syncs to OneDrive. Its quarantine
  (`.solid_quarantine`) and vault are synced too." The add still works; the warning stays on the folder card.

### 5. The database is unprotected

**Found:** the database lives in `.solid_runtime/pgdata` inside the app folder (`local_runtime.py:29,47`). `git clean -fdx`,
a re-clone or OneDrive locking can destroy it. There are no backups until a backup place is chosen
(`backup_runner.py:1058-1060`), no restore procedure (the drill only runs `pg_restore --list`), and dumps are plain
(unencrypted) even in a cloud-synced folder.

**Owner:** fix this; prompt the user to set the database path outside the app.

**Fix:**
- New setting `DATA_DIR` (in `.env`; default empty = old location). `local_runtime.py` and the launchers use
  `<DATA_DIR>/pgdata` and `<DATA_DIR>/redis-data`.
- **Prompt:** while the database is inside the app folder, Command Center shows a card "Move your database out of the
  app folder" with suggested places (another drive first; never a cloud-sync folder, never inside a watched folder).
  First runs on a new computer ask before creating the database.
- **Moving:** stop the worker and watcher, take a verified dump, stop PostgreSQL, copy `pgdata` with a hash check,
  update `.env`, start, check the row counts match, then keep the old folder (renamed `pgdata.moved-<date>`) until the
  owner removes it. Moving live data: the agent asks the owner before running it on a real computer.
- **Backups without a backup place:** a daily verified dump to `<DATA_DIR>/db_snapshots` (newest N kept, the existing
  rule), so there is always a recent copy. It shows "same drive as the database" until a backup place is chosen.
- **Restore:** `python backend/scripts/local_services.py restore <dump>` (stops services, restores into a new database,
  verifies, swaps; the old one is kept). Documented in `docs/SETUP.md`. The restore drill also restores into a
  throw-away database, not only `--list`.
- **Encryption:** to a cloud place the dump goes only inside restic (encrypted); without restic it is skipped with a
  plain warning, the same rule as private folders.
- `start.ps1` / `start.sh` warn when the app folder or `DATA_DIR` is inside a cloud-sync folder.

### 6. Watching the app's own folders

**Found:** `POST /api/roots` checks only for duplicates (`routes.py:75-100`), not that the folder exists or that it is not
the app folder. The scanner has no built-in ignore list (`reconciler.py:222`); `.solid_runtime` is ignored nowhere.

**Owner:** it should never happen.

**Fix:**
- `POST /api/roots` refuses (422 with a plain reason) a folder that does not exist, or that is, contains or is inside the
  app folder (`REPO_ROOT`), `DATA_DIR`, `MODELS_DIR` or the backup place.
- A fixed ignore list in `hashing.py` that the watcher and scanner always apply, whatever a folder's `ignore_globs` say:
  `.solid_quarantine`, `.solid_vault`, `.solid_cache`, `.solid_logs`, `.solid_runtime`, `.solid_models`, `*.solid_tmp`,
  and the folder marker from item 11.
- Startup check: an existing folder that breaks the rule is paused with an incident and a card explaining why.

## Priority 2: breakdowns and security holes

### 7. Any website could control the app (DNS rebinding) and read the live feed

**Found:** no host check (`main.py:73-79`); the WebSocket `/ws/events` accepts any origin (`routes_ws.py:13-15`). Only 4
endpoints need `X-Solid-Confirm` (S3 in the audit). Form-style POSTs reach rollback, offload, unseal, drop.

**Owner:** fix this.

**Fix (no new dependencies):**
- Starlette `TrustedHostMiddleware`: allow only `localhost`, `127.0.0.1`, `[::1]` (with any port).
- Every non-GET request must carry `X-Solid-Request: 1`; `frontend/src/api/client.ts` adds it. A custom header forces a
  browser pre-check, which other websites fail. Requests without it get 403.
- WebSocket: refuse when `Origin` is not the app's own (`http://localhost:5173`, `http://127.0.0.1:5173`).
- CORS list adds `http://127.0.0.1:5173`; raise the `fastapi` lower bound in `pyproject.toml` to the version whose
  strict content-type check we rely on.
- Tests: a request with a foreign Host, without the header, or a WebSocket with a foreign Origin is refused.

### 8. Failed jobs do not retry and files get stuck

**Found:** the docs promise 3 tries with backoff, then `AssetStatus.ERROR` and an incident. The code raises the error
after the first try, so arq ends the job: no retry, no ERROR, the file stays NEW or INDEXED (`arq_worker.py:76-77,85`).
No stuck-file sweep exists. Circuit breakers exist only for DeepSeek and Claude.

**Owner:** fix this. Docs are the final word, so the code is built to section 9 of `ARCHITECTURE.md`.

**Fix:**
- `_handle_terminal_job_failure` raises arq `Retry(defer=...)` with backoff (30 s, 2 min, 10 min), then on the last try
  sets ERROR, writes an incident and stops.
- New cron `stale_asset_sweep_job` (every 30 min): files in NEW or INDEXED longer than `STALE_ASSET_MINUTES` (default
  120) and not queued are re-queued once; the second time they become ERROR with a `STALE_ASSET` incident and a
  **Retry** button.
- Circuit breakers (the existing one in `incidents.py`) also around PostgreSQL, Redis and CUDA, one incident per outage.

### 9. Old approvals can move changed files

**Found:** proposals store no hash (`nodes.py:412-419,460-467`); approval moves whatever is at the path now
(`executor.py:97-99`). The typed `override_destination` is not limited to watched folders (`routes_graph.py:94`).

**Owner:** optimise this.

**Fix:**
- Store `sha256`, size and modified time in the proposal payload. On approval, compare. If the file changed, the
  proposal becomes **Out of date** (no move), and the file is queued for sorting again.
- `override_destination` goes through the same check as AI folders (`_safe_move_folder`): inside a watched folder or a
  project's canonical folder only.
- One open proposal per file: a new one replaces an older open one.
- Proposals older than `PROPOSAL_EXPIRY_DAYS` (default 30) expire (status **Expired**, nothing moved), shown on the
  Inbox with a "Sort again" button.
- Bulk approval keeps the rule: links in bulk, moves one by one.

### 10. OneDrive "online-only" files would be downloaded

**Found:** no placeholder handling; hashing opens every file (`hashing.py:28,45`, `reconciler.py:83,112`).

**Owner:** find a way so it does not download.

**Fix:**
- Before opening a file, read its attributes with `os.stat` (no new dependency). Windows:
  `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` (0x400000), `FILE_ATTRIBUTE_RECALL_ON_OPEN` (0x40000),
  `FILE_ATTRIBUTE_OFFLINE` (0x1000). macOS: `SF_DATALESS` in `st_flags`.
- Online-only files are **listed only**: name, size, dates; never hashed, read, thumbnailed, compared for duplicates,
  moved or backed up. They show as **Online only** with `text_source = cloud_only`.
- When a file becomes local (the owner opens it or marks it "Always keep on this device"), the next scan reads it
  normally.
- Backups skip online-only files and report "N online-only files not backed up; they are in your cloud".
- Setting `READ_ONLINE_ONLY_FILES` (default **off**) for owners who want them downloaded and read anyway.

### 11. A drive that comes back with another letter is not recognised

**Found:** drives are keyed by letter (`models_system.py:41`, `storage_volumes.py:55`); a root cannot be re-pointed
(`schemas.py:36-44`). If a missing root's path exists again but is empty (another drive got the letter), every file is
marked MISSING (`reconciler.py:250-256`).

**Owner:** put a token/signature in each folder so it is recognised next time.

**Fix:**
- Each watched folder gets a small hidden marker file `.solid_root` (JSON: folder id, a random token, created date and
  an HMAC signature made with a key kept in the secret store). Written on add and on the first scan for existing
  folders. The scanner and watcher never list it.
- Before every scan the marker is checked. Missing or not ours: the folder is **Not recognised**, the scan stops (no
  MISSING marks) and an incident explains it.
- Folder path gone: the app looks for the marker at the same path on the other drive letters (and the drive's volume
  serial as a second clue). When found, it asks "Your folder *Photos* is now at `F:\Photos`. Update?" On approval it
  re-points the folder and its files' paths in one transaction, after a database dump.
- Extra guard: if one scan would mark more than `MASS_MISSING_PERCENT` (default 20) of a folder's files missing, it stops
  and asks.
- Read-only drives (marker cannot be written): use volume serial plus a sample of file hashes.

### 12. Quarantine purge

**Found:** purge needs only the phrase `PERMANENTLY_PURGE` (`storage_analytics.py:203`); there is no minimum age; the path
check only looks for the folder name (`:34`). A file already gone is still logged as purged (`:221`). Backups leave
`.solid_quarantine` out (`backup_runner.py:38`), so cloud-offloaded files and vault originals have no local backup.

**Owner:** add a warning and optimise it.

**Fix:**
- **Warning screen** before purging: what will be deleted for good, the total size, and a red line for each file whose
  quarantine copy is the **only copy** (cloud offload, vault originals, conflict copies). For cloud offloads the app
  re-checks the cloud copy's checksum first; if it cannot, the file is left out.
- Minimum age `QUARANTINE_MIN_AGE_DAYS` (default 30); younger files cannot be purged.
- Path check: the file must resolve inside its own folder's `.solid_quarantine`.
- A file already gone is logged as **Missing**, not **Purged**.
- Backups include `.solid_quarantine` (setting `BACKUP_INCLUDE_QUARANTINE`, default **on**).
- Purge runs in batches with progress and shows the space freed.

### 13. The vault leaves the readable original

**Found:** sealing moves the plaintext original to `<folder>/.solid_quarantine/vault_originals/` (`personal_vault.py:475-501`),
where it stays until purged.

**Owner:** suggest a way forward. **Chosen (2026-12-17): A.**

**Options:**
- **A. Hold, then ask (chosen).** After sealing, the app decrypts the sealed copy once and checks its SHA-256
  matches the original. The readable original is held in quarantine for `VAULT_ORIGINAL_HOLD_DAYS` (default 7) with a
  visible "readable copy still on disk" note. After that the vault page asks "Remove the readable copy now?"; one click
  permanently removes that file only (logged, with the item 12 warning). Never automatic.
- **B. Keep as today.** The original stays in quarantine until a manual purge; the vault page shows a clear "readable
  copy still on disk" warning.
- **C. Ask straight away.** Same as A without the hold days.

---

## Priority 3: suggested solutions

| Problem | Suggested fix |
| --- | --- |
| Nightly jobs (scan 03:00, duplicates 02:30, reminders 08:00) are skipped if the PC was off | Store each job's last run; on worker start and every hour, run any daily job whose last run is over 24 h old (inside the workload guard). |
| Spend cap can be overshot by calls in flight; billed calls that fail are not counted | Reserve the estimated cost before each call (one database row lock), settle after; record a failed call's input estimate; at most 2 cloud calls at once. |
| An existing PostgreSQL or Redis on 5432/6379 is silently shared | The launcher checks who owns the port; if not ours, pick a free port and write it to `.env`. Add `API_PORT` / `UI_PORT` settings. |
| Installs are not reproducible | A constraints file for Python (`backend/constraints.txt`, generated with pip, no new tool); launchers use `npm ci`. |
| Locked files, long paths, folders without permission | `\\?\` long-path prefix on Windows; locked files retried later, not stored without a hash; skipped folders reported in one incident per scan; a locked file during a move gives a clear error. |
| History tables and caches only grow | Retention settings: resolved incidents 90 days, finished sorting checkpoints 30 days, thumbnails of gone files removed, usage logs summarised after a year. The audit log stays forever (by design). |
| Redis has no password; the database uses a default password | Generate both on first run and store them in `.env`. |
| API keys are plain text on Linux/macOS and in `.env` | Note in `docs/SETUP.md`; an OS keyring would be a new dependency (ask the owner). |
| Node version not checked | `engines` in `frontend/package.json` (`>=22.12`) and a version check in the launchers. |

## Docs and code alignment

Behaviour follows the docs; lists follow the code.

| Mismatch | Change |
| --- | --- |
| Section 9: retries with backoff, ERROR after 3, stuck-file sweep, breakers for DB/Redis/CUDA | Code (item 8) |
| Sorting AI: owner decision in `STATUS.md` says Claude Haiku does the cloud work; code and `ARCHITECTURE.md` / `ENGINEERING.md` try DeepSeek first | Code changes to Claude Haiku first; DeepSeek is used only as a backup when Haiku is unavailable (no key, spend cap, outage or circuit breaker open). Then `ARCHITECTURE.md` and `ENGINEERING.md` are updated. |
| Docs say the nightly jobs run at UTC times; code uses the computer's local time | Owner exception: the docs change to local time (code stays) |
| `docs/SETUP.md` says Node >= 18; tests need 22.12+ and the other docs say Node 22 LTS | Code: `engines` field plus a launcher check; `SETUP.md` corrected |
| `SETUP.md` hardware table says Windows 11 only; `AGENTS.md` says Windows 10/11 | `SETUP.md` corrected to Windows 10/11 |
| "RTX 3070 Ti" in code (`RTX3070TiManager` alias), tests and live docs, against the no-hardware rule | Code: alias removed, tests use a generic card; live docs scrubbed (`docs/history/` stays frozen) |
| Table counts (20 tables, not 17), live events (16, not 4), test list (36 files), watcher ignore list, folder tree | Docs corrected to the code |

## Resume status (2026-12-21)

Use this section to pick up work cleanly on a fresh branch from `main`.

### Done (merged and pushed on `main`)

- **Chunks B, D, G, H:** fully merged (live DB also moved to `DATA_DIR`; migration `0008_proposal_states` applied to the live DB).
- **Chunk A:** `A1`–`A8`, `A10`, and `A9` (Inbox "Needs your OK" list and private-categories switch).
- **Chunk C:** `C1`, `C2`, and `C3` (outage counting and incidents).
- **Chunk E:** `E1`, `E2` (preview and only-copy warnings), `E3`, and `E4` (decrypt round-trip check after sealing).
- **Chunk F:** `F1`, `F2` (refuse unsafe folder on add), `F3`, `F4` (online-only skip), `F5`, `F6`, and `F7` (marker relocate).
- **Chunk I (partly):** max 2 concurrent cloud calls per process, missed daily jobs catch-up (hourly check), 90-day resolved incident cleanup, pinned installs (`backend/constraints.txt` + `npm ci`), and SETUP API-key storage note.

### Ready to resume (no owner decision needed — pick one batch per branch)

- `A9-rem`: wire rail badge and toast for `CLOUD_CONSENT_NEEDED` (`App.tsx`, `InboxAuditPage.tsx`).
- `C3-rem`: make open circuit breakers pause/skip work while open (`incidents.py`, `arq_worker.py`, `gpu_service.py`).
- `E2-rem`: live cloud checksum re-check for cloud-offloaded files before purge (`storage_analytics.py`, `routes_analytics.py`).
- `E4-rem`: 7-day hold (`VAULT_ORIGINAL_HOLD_DAYS`) + "Remove the readable copy now?" vault prompt (`personal_vault.py`, `routes_vault.py`, `PersonalVaultPanel.tsx`).
- `F2-rem`: pause any unsafe existing watched folder found at startup with an incident (`main.py`).
- `F4/F7-rem`: volume-serial fallback matching for relocated drives + "Online-only" label in UI screens (`root_marker.py`, `storage_volumes.py`, frontend).
- `I2-rem`: full pre-call spend-cap reservation (DB row lock, settle after, estimate failed calls).
- `I5`: Windows `\\?\` long paths, locked-file retry/error handling, skipped-folder incident.
- `I6-rem`: 30-day finished sorting checkpoint cleanup, orphan thumbnail cleanup, yearly usage summary.
- `Batch Z`: final Opus audit across all merged fixes, `AGENTS.md` §8, and docs alignment (runs after the active batches above merge or park).

### Parked on owner decision (do not build until approved)

- `I3`: port ownership check and `API_PORT` / `UI_PORT` settings.
- `I7`: generated PostgreSQL and Redis passwords on first run.
- Real-file test run ([`docs/plans/2026-12-16-real-file-test-run.md`](2026-12-16-real-file-test-run.md)) — runs after Batch Z, on copies only.
- Rules stage 2 — waits for real-file test findings.

## Build order (chunks)

Chunks that touch the same files run one after another. Each chunk is split into small batches, each with its own
branch, tests, full check and merge into `main` (see [Batches for Claude Haiku 5.5](#batches-for-claude-haiku-55)).

| Chunk | Items | Main files | Runs | Status |
| --- | --- | --- | --- | --- |
| A. Privacy | 1, 2, 3 | `services/privacy.py` (new), `graph/nodes.py`, `llm_clients.py`, `duplicate_compare.py`, `expiry_tracker.py`, `project_rag.py`, Inbox and AI pages, one migration | first | Partly done (see [Resume status](#resume-status-2026-12-21): `A9-rem` left) |
| B. API security | 7 | `main.py`, `routes_ws.py`, `frontend/src/api/client.ts` | with A | Done |
| C. Jobs | 8 | `workers/arq_worker.py`, `services/incidents.py` | with A | Partly done (`C3-rem` left) |
| D. Database place | 5 | `local_runtime.py`, `scripts/local_services.py`, launchers, `backup_runner.py`, `backup_schedules.py`, Command Center card | with A | Done |
| E. Quarantine and vault | 12, 13 | `storage_analytics.py`, `personal_vault.py`, their routes and panels, `backup_runner.py` exclude list | after D (shares `backup_runner.py`) | Partly done (`E2-rem`, `E4-rem` left) |
| F. Folders | 4, 6, 10, 11 | `api/routes.py`, `schemas.py`, `hashing.py`, `reconciler.py`, `watcher/daemon.py`, `storage_volumes.py`, Dashboard | after A | Partly done (`F2-rem`, `F4/F7-rem` left) |
| G. Approvals | 9 | `graph/nodes.py`, `routes_graph.py`, `executor.py`, Inbox page | after A (shares `nodes.py`) | Done |
| H. Docs alignment | table above | `nodes.py` routing, `gpu_service.py`, tests, `package.json`, launchers, docs | after A and G | Done |
| I. Priority 3 | P3 table | various | after the real-file test, unless the owner says otherwise | Partly done (`I2-rem`, `I5`, `I6-rem` ready; `I3`, `I7` parked on owner) |

Migrations (A, G, maybe F) are additive. Anything that changes live data on a real computer (moving the database in D,
re-pointing a folder in F) asks the owner before it runs.

## Batches for Claude Haiku 5.5

**Owner decision (2026-12-17):** the build is done by Claude Haiku 5.5 workers, to keep cost low. One audit by a
stronger model checks everything once all batches are merged (batch Z).

### Rules for every batch

- **One concern, small scope:** at most about 3 source files plus their tests. The worker reads only the files and
  lines named in the batch and the item it fixes in this plan, never the whole repo. Keep the working context under
  100,000 tokens (Haiku costs 5 times more above that).
- **Brief:** the worker gets this plan's path and the batch ID, nothing else. Everything it needs is in the item text
  above and the batch row below.
- **Flow:** claim on the agent board, branch `fix/<batch-id>`, build, targeted tests, then the full check (`AGENTS.md`
  section 7), then merge into `main` and release the claim. Docs for the change are updated in the same batch.
- **Stop rule:** if a check fails twice, stop, park the batch under **Now** in `STATUS.md` with the reason, and move on.
  A parked batch is handed to Claude Sonnet 5.5.
- **Order:** batches in one chunk run one after another, top to bottom. Chunks run in the order of the chunk table
  above (A, B, C, D in parallel; then E, F, G; then H). Batch IDs give the order.
- **Safety:** no batch runs anything against live data or real user folders. Tests use `tmp_path` and mocks only.
  Batches marked **(audit focus)** touch privacy, deletion, security or the database, and get extra attention in Z.

### Chunk A: privacy (items 1-3)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| A1 (audit focus) | New `services/privacy.py`: `is_text_sensitive(text)` checks the full text with `SENSITIVE_PATTERNS`; `cloud_filename(name)` returns the file name only with the user name scrubbed; `is_private_asset(db, asset, root)` combines `local_only`, the text check and sensitive-category links (with the setting from A2). No callers yet. | `services/privacy.py`, `graph/nodes.py` (import only) | keyword at character 2500 found; path never in `cloud_filename`; category link makes a file private |
| A2 | Setting `PRIVATE_CATEGORIES_STAY_LOCAL` (default on): `config.py`, `.env.example`, `runtime_settings.py`, the runtime settings route | `config.py`, `runtime_settings.py`, `routes_system.py` | GET/PATCH round trip; default on |
| A3 (audit focus) | Classification uses `privacy.is_private_asset`; DeepSeek and Claude payloads send `cloud_filename`, never the path | `graph/nodes.py`, `services/llm_clients.py` | no payload contains a path separator or the root path |
| A4 (audit focus) | Duplicate comparison and expiry use the same helper and payload rule | `duplicate_compare.py`, `expiry_tracker.py` | private member blocks the group; expiry stays local for a category-linked file |
| A5 | Chat uses the shared helper; chat keeps treating sensitive categories as private even when the setting is off | `project_rag.py` | existing chat privacy tests still pass |
| A6 | Migration `0007`: `ActionType.CLOUD_SEND` (enum value only) | `db/models.py`, `alembic/versions/0007_*.py` | `test_migrations` upgrade/downgrade |
| A7 (audit focus) | Unverified images and scans (OCR text under `CLOUD_CONSENT_MIN_TEXT_CHARS`, default 40) never go to the cloud; one grouped `CLOUD_SEND` proposal per batch of files; event `CLOUD_CONSENT_NEEDED`. Duplicates and expiry skip the cloud for them. `is_private_asset` allows the cloud only after an approved `CLOUD_SEND` | `graph/nodes.py`, `services/privacy.py`, `event_bus.py` | empty-OCR image is never sent without approval; 200 photos make one notification |
| A8 | Deciding a `CLOUD_SEND` proposal: **Send** records consent and re-queues sorting; **Keep** closes it; **Always keep this folder** sets `local_only` | `routes_graph.py` | each button's effect |
| A9 | UI: "Needs your OK" list on Inbox with thumbnails and the three buttons, rail badge, toast; setting switch on AI & GPU Pipeline page; `client.ts` types | `InboxAuditPage.tsx`, `App.tsx`, `GpuPipelinePage.tsx`, `api/client.ts` | vitest for the list and switch |
| A10 | Docs: privacy rules, new setting, event and proposal type in `ARCHITECTURE.md`; `ENGINEERING.md` privacy section | docs only | - |

### Chunk B: API security (item 7)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| B1 | Frontend sends `X-Solid-Request: 1` on every non-GET request, including uploads (`DropFileModal`) | `api/client.ts`, components that call `fetch` directly | vitest checks the header |
| B2 (audit focus) | `TrustedHostMiddleware` (localhost, 127.0.0.1, [::1]); middleware refuses non-GET requests without `X-Solid-Request` (403); CORS adds `http://127.0.0.1:5173`. Must merge after B1 or the app breaks | `main.py` | foreign Host refused; missing header refused; normal requests work |
| B3 (audit focus) | WebSocket refuses a foreign `Origin`; raise the `fastapi` lower bound in `pyproject.toml`; docs | `routes_ws.py`, `pyproject.toml`, `ARCHITECTURE.md` | foreign Origin refused |

### Chunk C: jobs (item 8)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| C1 | `_handle_terminal_job_failure` raises arq `Retry` with 30 s / 2 min / 10 min backoff; after the last try sets ERROR and writes an incident | `workers/arq_worker.py` | three tries, then ERROR plus one incident |
| C2 | `stale_asset_sweep_job` cron every 30 min, setting `STALE_ASSET_MINUTES` (120): re-queue once, then ERROR with `STALE_ASSET` incident | `workers/arq_worker.py`, `config.py` | stuck asset re-queued once, then ERROR |
| C3 | Circuit breakers (existing helper in `incidents.py`) for PostgreSQL, Redis and CUDA, one incident per outage; check section 9 of `ARCHITECTURE.md` matches | `services/incidents.py`, `arq_worker.py`, `gpu_service.py` | breaker opens and closes; one incident |

### Chunk D: database place (item 5)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| D1 (audit focus) | Setting `DATA_DIR` (empty = today's place); `local_runtime.py` uses `<DATA_DIR>/pgdata` and `redis-data`; launchers pass it through | `config.py`, `local_runtime.py`, `start.ps1`, `start.sh` | paths built from the setting; default unchanged |
| D2 | Daily verified dump to `<DATA_DIR>/db_snapshots` when no backup place is set; to a cloud place only inside restic, else skipped with a warning | `backup_runner.py`, `backup_schedules.py` | dump runs without a place; cloud place without restic skips |
| D3 (audit focus) | `local_services.py restore <dump>`: restore into a new database, verify, swap, keep the old one; restore drill restores into a throw-away database | `scripts/local_services.py`, `backup_schedules.py`, `SETUP.md` | restore into a test database (`RUN_DB_TESTS`) |
| D4 (audit focus) | `local_services.py move-data <folder>`: stop, verified dump, copy `pgdata` with hash check, update `.env`, start, compare row counts, keep the old folder renamed | `scripts/local_services.py`, `local_runtime.py` | move between two `tmp_path` folders; refuses a cloud-sync or watched folder |
| D5 | Command Center card "Move your database out of the app folder" (status endpoint, suggested places); launcher warns when the app folder or `DATA_DIR` is in a cloud-sync folder | `routes_system.py`, `DashboardPage.tsx`, `start.ps1`, `start.sh` | card shows only when inside the app folder |

### Chunk E: quarantine and vault (items 12-13)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| E1 (audit focus) | Purge: minimum age `QUARANTINE_MIN_AGE_DAYS` (30); file must resolve inside its own folder's `.solid_quarantine`; a file already gone is logged as Missing | `storage_analytics.py`, `config.py` | young file refused; path outside refused; gone file logged Missing |
| E2 (audit focus) | Purge preview endpoint: total size and "only copy" flags; cloud offloads re-checked first and left out if the check fails; purge in batches; warning screen in the panel | `storage_analytics.py`, `routes_analytics.py`, `StorageQuarantinePanel.tsx` | only-copy flagged; failed cloud check excluded |
| E3 | Setting `BACKUP_INCLUDE_QUARANTINE` (default on) takes `.solid_quarantine` out of the backup exclude list | `backup_runner.py`, `config.py` | included when on, excluded when off |
| E4 (audit focus) | Vault option A: decrypt round-trip check after sealing; `VAULT_ORIGINAL_HOLD_DAYS` (7); after the hold the vault page asks "Remove the readable copy now?" (permanent, logged, with the E2 warning) | `personal_vault.py`, `routes_vault.py`, `PersonalVaultPanel.tsx` | prompt only after hold; never automatic |

### Chunk F: folders (items 4, 6, 10, 11)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| F1 | New folders start `local_only` (schema, model default, form); roots API returns a `sync_warning` when the folder is in a cloud-sync folder; folder card shows it | `schemas.py`, `db/models.py`, `api/routes.py`, `DashboardPage.tsx` | default true; warning for a OneDrive path |
| F2 (audit focus) | `POST /api/roots` refuses a missing folder, or one that is, contains or is inside the app folder, `DATA_DIR`, `MODELS_DIR` or the backup place; at startup such a folder is paused with an incident | `api/routes.py`, `main.py` | each refusal case |
| F3 | Fixed ignore list in `hashing.py`, always applied by the watcher and scanner, whatever `ignore_globs` say | `services/hashing.py`, `watcher/reconciler.py`, `watcher/daemon.py` | `.solid_runtime` ignored with empty `ignore_globs` |
| F4 | Online-only detection (Windows attribute bits, macOS `SF_DATALESS`) before opening a file; such files listed only (`text_source = cloud_only`); setting `READ_ONLINE_ONLY_FILES` (off) | `services/hashing.py`, `watcher/reconciler.py`, `config.py` | placeholder never opened (mocked `os.stat`) |
| F5 | Backups skip online-only files and report the count | `backup_runner.py` | count reported (after E3) |
| F6 (audit focus) | `.solid_root` marker (folder id, token, date, HMAC signed with a key in `secret_store`): written on add and first scan; checked before every scan; missing or foreign stops the scan with an incident; mass-missing guard `MASS_MISSING_PERCENT` (20) | `watcher/reconciler.py`, new `services/root_marker.py`, `secret_store.py` | foreign marker stops scan; 30% missing stops and asks |
| F7 (audit focus) | Folder gone: look for its marker on other drive letters (volume serial as second clue); endpoint and Dashboard prompt to re-point after a database dump, in one transaction | `services/root_marker.py`, `storage_volumes.py`, `api/routes.py`, `DashboardPage.tsx` | marker found on a second `tmp_path` "drive"; paths updated together |

### Chunk G: approvals (item 9)

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| G1 | Migration `0008`: proposal statuses **Out of date** and **Expired** (enum values only) | `db/models.py`, `alembic/versions/0008_*.py` | `test_migrations` |
| G2 (audit focus) | Proposals store `sha256`, size and modified time; approval compares them and marks the proposal Out of date (no move) and re-queues sorting if the file changed; `override_destination` checked with `_safe_move_folder` | `graph/nodes.py`, `routes_graph.py` | changed file not moved; outside destination refused |
| G3 | One open proposal per file; `PROPOSAL_EXPIRY_DAYS` (30) cron expires old ones; Inbox shows Out of date / Expired with "Sort again" | `graph/nodes.py`, `arq_worker.py`, `InboxAuditPage.tsx` | older open proposal replaced; expiry |

### Chunk H: docs alignment

| Batch | Do | Main files | Tests |
| --- | --- | --- | --- |
| H1 | Sorting: Claude Haiku first, DeepSeek only as a backup; update `ARCHITECTURE.md` and `ENGINEERING.md` | `graph/nodes.py`, docs | routing with each key combination |
| H2 | Remove the `RTX3070TiManager` alias and hardware names from code, tests and live docs (not `docs/history/`) | `gpu_service.py`, tests, docs | existing tests pass with a generic card |
| H3 | `engines` (`>=22.12`) in `package.json`, Node version check in launchers; `SETUP.md` Node and Windows 10/11 fixed | `package.json`, `start.ps1`, `start.sh`, `SETUP.md` | - |
| H4 | `ARCHITECTURE.md` lists corrected to the code: tables, events, test files, folder tree, ignore list, nightly times in local time | docs only | - |

### Chunk I: Priority 3 (after the real-file test)

One batch per row of the [Priority 3 table](#priority-3-suggested-solutions), I1-I9 in that order. The spend-cap batch
(I2) and the password batch (I7) are **(audit focus)**.

### Batch Z: final audit

After every batch above is merged (or parked), one audit by Claude Opus 5.5 (high). It checks:

- Each item in this plan against the code, with file and line evidence. Batches marked (audit focus) are checked
  first.
- The safety rules in `AGENTS.md` section 8.
- That the docs match the code (docs are the final word).

The audit runs the full check, writes its findings to a new plan file, and fixes nothing itself. The owner then picks
what to fix.

## Owner decisions (2026-12-17)

1. **Vault (item 13):** option A, hold the readable original 7 days, then ask.
2. **DeepSeek:** kept only as a backup when Claude Haiku is unavailable.
3. **Nightly job times:** the docs change to the computer's local time.
4. **Agent board:** agents may push claims, heartbeats, releases and the merge lock to the `agent-board` branch without
   asking (see `AGENTS.md` section 3). Every other push still needs the owner's OK.
5. **Building:** not yet. Start with chunks A-D only when the owner says so. *(Superseded 2026-12-21: chunks A–H and part of I are built; see `STATUS.md` for what remains.)*
6. **Workers:** Claude Haiku 5.5 builds the batches; parked batches go to Claude Sonnet 5.5; one final audit (batch Z)
   by Claude Opus 5.5 after everything is merged.

## Cleared (not a problem)

- Cloud offload moves files to quarantine; it does not delete them.
- Every cloud call has the spend guard.
- Chat applies the strictest privacy rules in the app.
- The privacy check reads file text, not only names (but only the first 2000 characters: item 1).
- No database dumps pile up in the app folder.
- Previews cannot read files outside the watched folders.
- The watcher already skips the vault folder.
- Quarantine purge is the only permanent deletion of user files.
