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
[Owner decisions](#owner-decisions-2026-12-17)). **Status:** approved plan, not started; the owner said not to build yet.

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

## Build order (chunks)

Chunks that touch the same files run one after another. Each chunk: own branch, targeted tests while building, the
full check (`AGENTS.md` section 7) at the end, then a merge into `main`.

| Chunk | Items | Main files | Runs |
| --- | --- | --- | --- |
| A. Privacy | 1, 2, 3 | `services/privacy.py` (new), `graph/nodes.py`, `llm_clients.py`, `duplicate_compare.py`, `expiry_tracker.py`, `project_rag.py`, Inbox and AI pages, one migration | first |
| B. API security | 7 | `main.py`, `routes_ws.py`, `frontend/src/api/client.ts` | with A |
| C. Jobs | 8 | `workers/arq_worker.py`, `services/incidents.py` | with A |
| D. Database place | 5 | `local_runtime.py`, `scripts/local_services.py`, launchers, `backup_runner.py`, `backup_schedules.py`, Command Center card | with A |
| E. Quarantine and vault | 12, 13 | `storage_analytics.py`, `personal_vault.py`, their routes and panels, `backup_runner.py` exclude list | after D (shares `backup_runner.py`) |
| F. Folders | 4, 6, 10, 11 | `api/routes.py`, `schemas.py`, `hashing.py`, `reconciler.py`, `watcher/daemon.py`, `storage_volumes.py`, Dashboard | after A |
| G. Approvals | 9 | `graph/nodes.py`, `routes_graph.py`, `executor.py`, Inbox page | after A (shares `nodes.py`) |
| H. Docs alignment | table above | `nodes.py` routing, `gpu_service.py`, tests, `package.json`, launchers, docs | after A and G |
| I. Priority 3 | P3 table | various | after the real-file test, unless the owner says otherwise |

Migrations (A, G, maybe F) are additive. Anything that changes live data on a real computer (moving the database in D,
re-pointing a folder in F) asks the owner before it runs.

## Owner decisions (2026-12-17)

1. **Vault (item 13):** option A, hold the readable original 7 days, then ask.
2. **DeepSeek:** kept only as a backup when Claude Haiku is unavailable.
3. **Nightly job times:** the docs change to the computer's local time.
4. **Agent board:** agents may push claims, heartbeats, releases and the merge lock to the `agent-board` branch without
   asking (see `AGENTS.md` section 3). Every other push still needs the owner's OK.
5. **Building:** not yet. Start with chunks A-D only when the owner says so.

## Cleared (not a problem)

- Cloud offload moves files to quarantine; it does not delete them.
- Every cloud call has the spend guard.
- Chat applies the strictest privacy rules in the app.
- The privacy check reads file text, not only names (but only the first 2000 characters: item 1).
- No database dumps pile up in the app folder.
- Previews cannot read files outside the watched folders.
- The watcher already skips the vault folder.
- Quarantine purge is the only permanent deletion of user files.
