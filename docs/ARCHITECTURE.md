# Solid Engine v2 — Architecture

Solid Engine v2 is a zero-loss local data guardian, deduplicator, hybrid semantic search engine, and Project/Personal knowledge linker built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Redis + ARQ**, **LangGraph**, a **hardware-adaptive local worker** (CPU or optional NVIDIA CUDA), **Claude Haiku** (primary cloud) / **DeepSeek** (backup), and a **React + TypeScript + Tailwind** Web Control Center.

---

## 1. Safety Invariants

All non-negotiable zero-loss, privacy, HITL, spend-guard, GPU lock, and self-watch invariants live in [`AGENTS.md` §8](../AGENTS.md#8-safety-invariants-never-weaken-these).

- **App history cleanup:** `retention_cleanup_job` (05:10, caught up if the PC was off; `services/retention.py`) cleans only the app's own records: resolved incidents after 90 days, saved steps of sorting runs that finished over 30 days ago (never one with an open approval), thumbnails of files that were purged, sealed in the vault or no longer listed, cloud calls older than a year, which become one total per month and model in `api_usage_monthly`, and activity entries older than a year. The audit log is never cleaned.
- **Database dump retention:** the one deliberate deletion of backups is redundant `db_snapshots` dumps (and `.sha256`) beyond `keep_db_copies` (default 14, 1–365), deleted only after the newest dump passes SHA-256 and `pg_restore --list`. Without a backup place, nightly dumps go beside the database (`DATA_DIR` or `.solid_runtime/db_snapshots`).
- **One folder per computer in the backup place:** database copies, folder copies and a new restic repository go into a folder named after the computer plus a random id, kept in the database (a database brought to another computer gets a new one). Nothing outside it is pruned, overwritten or counted. Copies made before this stay where they are, and so does an earlier restic repository, for the backup place it was made at. A restic run that could not read every file is `incomplete`: its snapshot is kept and the first ten unread files are named, but it is not a good or verified backup. Every watched folder that is read is copied, paused ones too; one that is unsafe to copy or not recognised by its mark is named and the run is `partial`; a paused one that is not there is named only.
- **A plain folder backup keeps earlier versions (`modules/backups/earlier.py`):** before robocopy or rsync runs, each backed-up file it would overwrite with other content is moved to `earlier/<run time>/` in this computer's folder. The app never deletes anything there, and nothing that restores, compares or counts the backup reads it. Each move is written down on the drive first, so a file whose new copy does not arrive goes back, also after a cut run. A run that lacks the room for old and new stops before moving anything. A file later sealed in the vault or purged stays readable there. The copy is then compared with the originals as they were just before the tool started (name, size, modified time): a file added or written to since is counted, the run says how many, and the next backup takes it. A folder where only such files were found does not count as compared.
- **The place must be there:** on Linux and macOS a drive that is not mounted looks like an empty folder. Choosing a folder place writes a mark in it (`.solid_backup_place`, a random id; one already there is taken over), and nothing is written into the place unless the mark matches: asked before the database copy, before each folder, and before restic setup and snapshots. A place chosen before this, or set in `.env`, gets its mark only when a backup this app recorded is in it and, on Linux and macOS, it is not on the data's disk; otherwise choose it again. Reading and restoring never ask for the mark. A folder named for one run must already carry one.
- **Cloud backup place:** nothing goes there unencrypted, because the database holds text read from private files. With restic, the database and files go into the encrypted repository. Without restic neither is sent, the verified dump stays on this computer and the run is reported as partial.
- **Weekly restore drill** (`modules/backups/drill.py`): the newest complete backup's database copy goes into a throwaway database, and a random sample of its files is restored (restic) or copied out (plain copy) into the data folder and compared with the hashes the database held. A file is damaged only when it fails twice; files found damaged are tried first until a drill passes there. It never runs on battery, records nothing when it cannot be done (the Backups page keeps the date, and says when it has not been possible for four weeks), removes its copies, and names damaged files on the screen only.
- **What the privacy check knows:** words such as passport or medical (with a few Urdu words), ID, passport, bank account and card numbers (with their check digits where they have them), a list of mobile numbers, access keys, and files made to hold secrets (`.env`, key files, password stores), which are private by their name, as is a name made of two letters and seven digits (a passport number). A chat question passes the same check, so a private-looking one is answered on this computer.
- **Uploading a file to the cloud:** without the owner's override a file goes only when the app can show that all of it was read and nothing in it looks private: a text file of at most 32,000 characters and fewer than 24 passages; a PDF whose every page has its own text and no picture, with no attachments, notes, form fields or earlier version; a Word file whose every part was read (body, tables, text boxes, headers, footers, notes, comments, tracked changes) and that holds no picture, embedded file or macro; a picture or a sound file whose text is complete. Properties, bookmarks, picture notes, link addresses and a Word file's field codes, names and variables are checked for private words too. A web page, a PDF that holds a script and a text file with a picture written into it are not sent. Everything else is blocked with what was not read. The look is at the very bytes sent: the file's hash is checked before the look and again before the copy.
- **Where an upload goes:** a new file goes to `Solid Engine/<folder id>/<path in the folder>`, under the chosen subfolder, so two watched folders never claim one path; the id only, never the folder's name. A file whose checksum is already in the cloud keeps the path it has there. A cloud copy is updated only when it is one this app uploaded from that file; any other is never replaced.
- **After a database is loaded on another PC:** uploads recorded before the load are history only (`CLOUD_UPLOAD_ELSEWHERE`), so no cloud copy is replaced on their word, and a file is set aside or purged only against a copy uploaded from this PC. Each folder that came with it gets a new place (`watched_roots.cloud_place`), and the Cloud page says first how much is already there and how much would be sent. A copy under another watched folder's place (`Solid Engine/<id>`) is never relied on (`services/cloud_trust.py`).
- **Known limits of that check:** text a reader misreads in a picture and the tags of a sound or video file are not looked at. Whether a photo says where it was taken is looked at and said on the Upload screen.

---

## 2. System Architecture & Processing Pipeline

The pictures follow the [C4 model](https://c4model.com/): the system and what it talks to (level 1), the programs inside it (level 2), the parts inside the backend (level 3). The code is level 4.

### 2.1 Context (level 1)

```mermaid
flowchart LR
    OWNER(["Owner"])
    APP["Solid Engine<br/>(runs on the owner's PC)"]
    FILES[("Watched folders<br/>on local drives")]
    AI["Cloud AI<br/>Anthropic (Claude), DeepSeek"]
    BACKUP[("Backup place<br/>local drive or cloud")]
    SOURCES["Download sources<br/>Python, npm, GitHub, model hubs"]

    OWNER -->|"browses, searches, approves"| APP
    APP -->|"reads; moves only after approval"| FILES
    APP -->|"allowed text, images and file names"| AI
    APP -->|"backups and offloaded files"| BACKUP
    APP -->|"program parts and add-ons"| SOURCES
```

Cloud AI and a cloud backup place are optional; without keys or a cloud place the app works on the PC alone once it is installed. The libraries that load models have their usage reports switched off (`app/config.py`). Models are downloaded only when the owner presses Install; reading and searching load them from disk (`services/model_store.py` for the GPU add-on). Search, scan and speech models are asked for by exact version (`services/model_pins.py`).

### 2.2 Containers (level 2)

The launcher starts these programs. All of them listen on this computer only. `SolidEngine.bat` / `start.ps1` on Windows and `start.sh` elsewhere hand over to the supervisor (`scripts/run_app.py`), which starts, watches, restarts and stops them.

```mermaid
flowchart TB
    UI["Control Center<br/>React, in an Edge/Chrome app window"]
    API["API<br/>FastAPI :8000"]
    WORKER["Worker<br/>ARQ jobs and nightly schedule"]
    WATCH["Watcher<br/>watchdog daemon"]
    PG[("PostgreSQL + pgvector<br/>catalogue, vectors, approvals, audit log")]
    REDIS[("Redis<br/>job queue, live events, caches")]
    FILES[("Watched folders<br/>and their quarantine")]
    LOCALAI["Ollama (optional)<br/>local AI"]
    CLOUD["Cloud AI and cloud storage"]

    UI -->|"built screens, /api, /ws"| API
    API --> PG
    API --> REDIS
    API --> FILES
    API --> CLOUD
    API --> LOCALAI
    WATCH --> FILES
    WATCH -->|"reads folder list"| PG
    WATCH -->|"queues jobs"| REDIS
    REDIS -->|"jobs"| WORKER
    WORKER --> PG
    WORKER --> FILES
    WORKER --> CLOUD
    WORKER --> LOCALAI
```

### 2.3 Backend components (level 3)

Calls go downwards. Services never import routers ([`ENGINEERING.md` §1](ENGINEERING.md#1-module-design-and-lifecycle)).

```mermaid
flowchart TB
    subgraph IN["Entry points"]
        ROUTES["API routers<br/>app/api"]
        JOBS["Background jobs<br/>app/workers"]
        SCAN["Watcher and reconciler<br/>app/watcher"]
    end
    GRAPH["Sorting workflow<br/>app/modules/sorting (LangGraph)"]
    subgraph SVC["Services, app/services"]
        READ["Reading and search<br/>hashing, dedup, extractors, OCR,<br/>transcription, embeddings"]
        PRIV["Privacy gate<br/>privacy.py"]
        COST["Spend guard<br/>cost_guard.py"]
        LLM["Cloud door<br/>cloud_door.py"]
        MOVE["Safe mover<br/>executor.py"]
        KEEP["Protection<br/>modules/backups, modules/vault,<br/>folder_guard, root_marker"]
    end
    DB["Data models<br/>app/db"]

    ROUTES --> GRAPH
    JOBS --> GRAPH
    ROUTES --> SVC
    JOBS --> SVC
    SCAN --> READ
    GRAPH --> PRIV
    GRAPH --> COST
    GRAPH --> LLM
    GRAPH --> MOVE
    SVC --> DB
    GRAPH --> DB
```

### 2.4 Processing pipeline

```mermaid
flowchart TD
    FS["Local Watched Folders"] -->|"watchdog 4s debounce"| W["Watcher Daemon (app/watcher/daemon.py)"]
    CRON["Nightly 03:00 (local time) / Manual"] --> REC["Reconciler (app/watcher/reconciler.py)"]
    W -->|"Enqueue via Redis"| INGEST["ARQ: ingest_file_job"]
    REC -->|"upsert_single_file"| DEDUP["3-Stage Exact Dedup (size -> fast_hash -> sha256)"]
    INGEST --> DEDUP
    INGEST -->|"listed as AssetStatus.NEW"| READ["ARQ: read_new_files_job (background batches)"]
    REC -->|"listed as AssetStatus.NEW"| READ
    READ --> EXTRACT["extract_and_embed_job"]

    EXTRACT -->|"CPU First: txt/md/code/pypdf; Office, email and web pages: the reader process"| CPUEXT["extract_content_cpu (extractors.py)"]
    CPUEXT -->|"needs_ocr = True"| DOCLING["services/ocr.py: Docling / Windows OCR / Tesseract"]
    CPUEXT -->|"needs_transcription = True"| WHISPER["waiting_transcript -> faster-whisper (transcription.py)"]
    CPUEXT --> EMBED["services/embeddings.py: BGE-M3 (CUDA) or E5 small (ONNX CPU)"]
    DOCLING --> EMBED
    WHISPER --> EMBED

    EMBED -->|"Save vector + INDEXED"| NEARDEDUP["Near-Dedup: pgvector & pHash"]
    NEARDEDUP -->|"Enqueue"| CLASSIFY["ARQ: classify_asset_job"]

    CLASSIFY --> LG_CTX["LangGraph: load_context -> rule_fastpath"]
    LG_CTX -->|"SmartRule hit"| APPLY["apply_or_propose"]
    LG_CTX -->|"No rule hit"| PRIV["privacy_gate"]
    PRIV -->|"Redis cache hit"| APPLY
    PRIV -->|"local_only / PII / unverified image / no key"| LOCAL["local_vlm_classify (Ollama or quick guess)"]
    PRIV -->|"Non-sensitive & Claude key set"| CLAUDE["claude_escalate (Claude Haiku: primary)"]
    PRIV -->|"Non-sensitive & only DeepSeek key"| DS["deepseek_classify (DeepSeek: backup)"]
    CLAUDE -->|"answer"| APPLY
    CLAUDE -->|"refusal / cap / error"| DS
    DS -->|"answer"| APPLY
    DS -->|"cap / error / no answer"| LOCAL
    LOCAL -->|"always a LINK proposal"| APPLY

    APPLY -->|"default: approvals are manual, or conf below the limit"| INBOX["Inbox: a suggestion waits (AssetStatus.INBOX)"]
    APPLY -->|"automatic mode, conf >= 0.85, no move"| LINKED["Auto-create AssetLink (LINKED)"]
    APPLY -->|"any move"| HITL["ActionProposal + interrupt()"]
    HITL -->|"User Approves"| EXEC["SafeExecutor.move_asset + AuditLog"]
```

### Key Subsystems

- **Watcher & Reconciler (`app/watcher/daemon.py`, `reconciler.py`, `services/workload.py`):**
  - 4 s debounce on `enabled=True` roots (`list`/`skip` folders skip live watching and update on the nightly 03:00 scan).
  - The first documents of a folder just added (up to 200 of at most 20 MB, in its first 24 hours) are read at once, also while the PC is in use, busy or outside night hours; never while paused or on battery, and without scans, speech or pictures. Sorting and expiry dates follow with the catch-up.
  - Scans and watching only *list* files; `read_new_files_job` reads them in background batches, one batch after another for up to 4 minutes a run, letting a question or another job in between two files and stopping after the current file on pause or stop, at below-normal priority under the workload guard (not paused, plugged in, schedule `anytime`/`idle`/`night`, PC not busy).
  - A new folder starts with an ignore list (`default_ignore_globs`: `.git`, `node_modules`, temp files and the like), which the owner can change or clear per folder. The app's own `.solid_*` folders (`MANDATORY_IGNORE_GLOBS` in `hashing.py`) are always ignored.
  - A database folder (`PG_VERSION` beside `base` and `global`, such as an old copy left after a move) is not scanned or watched; a scan says so (`SCAN_DATABASE_SKIPPED`).
  - Unreadable folders are reported (one `SCAN_FOLDERS_SKIPPED` incident per scan), files in them are not marked missing, a file locked by another program is retried on each scan, one scan runs per folder at a time (a second one is told so), a scan that stops part way leaves a `SCAN_FAILED` incident, a file is marked `ERROR` only when it is at fault (a full disk, a silent database or memory trouble makes it wait, `services/pc_faults.py`; a file that runs the computer or the reader out of memory three times does end as failed), a failed approved move marks its proposal `FAILED` with a clear reason and can be sorted again, and Windows long paths use the `\\?\` form (`hashing.openable_path`).
  - Folder guard (`services/folder_guard.py`): a folder that is, holds or sits inside the app folder, `DATA_DIR`, the models folder or the backup place is refused when added; at startup an already watched one is paused (not deleted) with a `ROOT_UNSAFE_PAUSED` incident. A backup place that holds, or sits inside, a watched folder (paused ones too) or the app is refused when chosen, and nothing is written into one chosen earlier; switching a folder on again asks the guard again.
  - A moved database (`services/lost_database.py`): each good start notes the PostgreSQL system identifier, its latest checkpoint and the watched folders in `.solid_runtime/database-identity.json`. When `DATA_DIR` no longer holds the database, `prepare` asks before anything starts and accepts only a folder with that identifier, outside the app, synced, network and watched places. While the app runs, the note is made again every hour and at a clean stop.
  - Data folder rights (`services/folder_rights.py`, Windows): folders that hold only the app's own things are kept to this account, SYSTEM and Administrators (at a first database and a move). A backup place's rights are never changed. The Dashboard card says when an existing one is open to others and corrects it on a click.
  - Choosing a folder: a path is typed, pasted or picked. Browse (`services/folder_picker.py`) opens the folder window on this computer in its own short-lived process with a fixed script; it returns only the path, which goes through the same guard as a typed one.
  - Project containers (`is_project_container=True`) index only top-level `README*` / `*.md` inside project subfolders.
  - Cloud placeholders (Windows offline/recall-on-access, macOS dataless) are listed only unless `READ_ONLINE_ONLY_FILES` is on; backups skip them (`robocopy /XA:O`).
  - Signed `.solid_root` marker (`services/root_marker.py`): missing/mismatched markers stop scans (`ROOT_NOT_RECOGNISED` incident); `services/relocate.py` re-points moved drive letters after a verified DB dump. Records, sealed items and project folders under the old place follow in the same transaction (`services/folder_records.py`). Audit entries are never rewritten; undo reads where a path they name is now.
  - **Intake folder** (`is_intake`, `services/intake.py`): a watched folder files are dropped into. Always private, apart from every other watched folder, and on a cloud-synced place only after a second yes. A file is read once it has stopped changing for 30 s and opens. Every filing of its files is a proposal, rules and auto mode included; a moved file keeps the folder's privacy; nothing is proposed to move into it. A file filed into an open folder stays private; the owner may release one such file at a time, from its row, after the same whole-file check as Upload (`services/intake_release.py`), and may take that back.
  - **File map** (`services/file_map.py`, `/api/file-map`): searches this PC's records by name, with the drive and date each was last seen from the stored state, and writes them as an unencrypted gzip JSON Lines file under the same place rules as the settings file. Private folders and private files are left out unless ticked for that export. A watched folder keeps the label and serial of the disk it was last recognised on, so another disk on the same letter is not taken for it. No drive is read. Maps from other PCs are read behind the request (`services/file_map_import.py`, tables `file_maps` and `file_map_entries`): all or nothing, with the limits checked while unpacking. Their names are only searched and shown, never opened or written into an export, and the database copy holds them too.
  - **Settings file** (`services/settings_file.py`, `POST /api/settings-file`): this PC's projects, categories, rules, folder settings by folder name and preferences as one unencrypted JSON file. Written by the app into a folder on this computer that no cloud drive uploads and nothing watches. Keys, passwords, file names, contents and full paths are never in it. Another computer reads it as untrusted input (`services/settings_import.py`): a preview changes nothing, only ticked lines are taken, only for the file and state that were previewed, and nothing gets looser: privacy only on, reading only less, spend cap only down, rules switched off.
  - A private folder is not removed while removing it would end the privacy of a file (`services/root_removal.py`).
  - A file renamed or moved outside the app, inside the same watched folder, keeps its record and links: it is matched by `size_bytes + fast_hash` + `sha256` against a record whose old path is empty (`EXTERNAL_MOVE_DETECTED`). `sha256` is recorded when a file is read and filled in for older records by `fill_missing_hashes_job`. Listed and cloud-only files are never hashed, so their renames are not recognised.
  - A `MISSING` file that returns or is found again gets its earlier status back (`status_before_missing`); one whose content changed is read again.
  - A project may hold a folder template and a name template (`PUT /api/projects/{id}/naming`; parts: year, month, date, type, project, name). `services/naming.wanted_name` is the one answer to "what would this file be called": plain code, no disk, database or network. A rename is a move, so it only ever becomes a proposal, also in auto mode and for rules. The date is taken from the document only where a labelled line gives it one way, otherwise from the file, and the proposal says which. A private kind of document is written as "Document", a private name is left as it is, the ending never changes, and a file already where the template puts it gets no proposal.
  - An approval that cannot run never looks done: a refused destination leaves the proposal waiting, a file renamed or changed since it was proposed becomes `OUT_OF_DATE`, and unanswered proposals expire (04:15, caught up if the PC was off). A move or link takes one answer. An approved move lands under exactly the name that was shown, with the content that was shown, or nothing moves and the reason is kept on the proposal. A name that is already taken leaves the proposal waiting, so another can be typed. `POST /api/move-sets` lists the waiting moves, at most 500 and the oldest first, with what each would be filed under, and notes why one could not be approved with the others; it moves nothing, and a new list removes the older unanswered ones. `POST /api/move-sets/{id}/decide` takes a list's fingerprint and the ticked lines, once, and answers at once; then every ticked line is checked again (content included) and nothing moves if one differs. The files move one by one as single approvals do, each entry carrying the list's id. A failed move or a closing app stops the run, and lines not started wait again. `GET /api/move-sets/{id}` shows the progress and `GET /api/move-sets/latest` finds the list again after a reload. `POST /api/move-sets/{id}/undo` puts a list's moves back, the last first, each by the exact single undo: a file that cannot go back stays and says why, and the others still go. Where a file would go is asked again when the answer is given, typed or suggested, and a shown folder that has become a link to another place is refused.
- **Moves and undo (`services/executor.py`):**
  - Every move, quarantine and undo is written to the audit log as pending and committed before the file moves (`MOVE_PENDING`, `QUARANTINE_PENDING`, `ROLLBACK_PENDING`). A move the disk refuses is closed as `*_NOT_DONE`. Neither kind can be undone.
  - At start the API settles what was cut off, by where the file with that hash is: it records the move (and finishes its approval) or closes the entry. No file is moved. A file found in neither place stays pending until a later start. An approval cut off before anything moved is asked again. The start also removes the one half-written copy an entry names (a move to another drive, a sealed copy, a readable copy being unsealed), while the whole file is still there: these are the app's own unfinished copies, never a tracked file, so rule 1 is not touched. Nothing is removed by a name pattern.
  - Sealing in the vault, a restore that replaces a file and a cloud offload are written down the same way before the file moves, and settled the same way. A sealed copy is flushed to disk before its entry is written, and one found damaged at the next start is listed as damaged. A file changed while it was being sealed stays where it was, and one sealing runs at a time.
  - Undo puts a file back under its old name with its earlier status and links, or says why it cannot. A move that set another file aside is undone with it.
  - Every suggestion sorting makes, however sure, is kept in `suggestions` (`db/suggestions.py`) with the file's hash, the method and the owner's answer: approved, rejected, filed by hand there or elsewhere, the link removed, or the move undone. An automatic link nobody touched has no outcome. Removing a watched folder clears its rows. Nothing is sent anywhere.
  - `GET /api/sorting/accuracy` counts those answers by method and by project as right, wrong and not judged. The dashboard shows a percentage only from 20 judged answers. It is counted on this computer.
  - A project may have its own, higher limit for filing without asking (`projects.auto_limit`, 0.85 to 0.97). It is only ever proposed, from 30 judged cloud-AI answers (`modules/sorting/limits.py`), and set on the owner's yes, which is logged. It decides nothing else: rules are unaffected, and local AI never files by itself. A file under its project's limit waits in the Inbox as a proposal.
  - Rules are suggested from files already filed the same way (at least 3), by folder, ending and name words (`modules/rules/suggest.py`, every 10 minutes while Rules is on). A suggested rule is switched off, is checked against the filed files before it can be switched on, and once deleted is not suggested again. A rule's card says how often its answers were right and wrong.
  - Approving a move or a link makes the link itself, whatever the Rules switch says; Rules only decides whether something is learned from it. System Check counts files marked as filed with no link.
  - Removing a wrong link touches no file. It is recorded as `LINK_REMOVED`, turns down a move still waiting that would file into that place, and returns a file with no other link to the Inbox. The project is learned again from the files still linked, and with none left what it learned is cleared.
  - A removed link is only ever proposed again, also for a rule or in automatic mode, until the owner links it by hand. An undo leaves a file marked as filed only when a link is left.
  - A file changed since it was moved is refused. The refusal names the hash it has now; only a second request carrying that hash ("Move the current version back") moves it, and the entry says the content differed.
  - A file moved again outside the app is refused with the place it is at, when the folder scan's own entries (`EXTERNAL_MOVE_DETECTED`) lead from where the app left it to there. A second request naming that place moves it back from there. A move set aside as a pair is not offered this.
  - A file whose move the owner undid is not proposed for a move into that folder again. Filing it there is still offered.
- **3-Stage Exact & Near Deduplication (`hashing.py`, `app/modules/duplicates`):**
  - Exact: `size_bytes` → `blake2b` 16-byte `fast_hash` → streaming `sha256` (`WorkLevel.LIST` files are never hashed).
  - Near-Text: `pgvector` cosine similarity (BGE-M3 `0.94`, E5 `0.97`) or 3-word shingle Jaccard (`>= 0.78`) without vectors; Near-Image: 64-bit pHash Hamming distance `<= 4`.
  - Nightly `duplicate_sweep_job` (02:30) catches up older files; `compare.py` compares via saved summary → Claude Haiku → local AI → `difflib` (private members keep the group local).
  - Keeping all of a group ("Keep both" for a Word, Excel or PowerPoint file and a PDF) is remembered with each file's state: the same files are not grouped again until one changes. The side-by-side comparison reads both files now, on this computer (`side_text.py`), and says identical only when both were read to the end.
- **Expiry Dates (`app/modules/expiry_dates`):**
  - Runs during `extract_and_embed_job` on `read`/`full` files (never fails the job); order: Claude Haiku (normal files, image shrunk to 1568 px) → local AI → date regexes.
  - AI runs only on expiry-like docs; answers are strict-validated (`expires_on`, `document_type`, `title`, `evidence` in text) and cached 30 days in Redis; `verified_by_user` / renewed / dismissed rows are never overwritten.
  - `expiry_reminder_job` (08:00 daily) emits deduplicated `EXPIRY_REMINDER` events at `reminder_days_before`, 30, 7, and 0 days.
- **Words for search (`app/db/words.py`):** the database keeps the words of every passage (`asset_chunks.words`) and file name (`assets.name_words`) itself; `se_search_query` turns a question into the matching query. Both cut text the same way, so Urdu words, dashed numbers and parts of names are found.
- **One search over passages (`services/passage_search.py`):** the Search screen (`find_files`, one file once with its best passage) and chat (`find_passages`) use it. It finds passages by words, file name and meaning, ranks every match in the database (an old file is not left out for newer ones), says why each was found, and never returns a missing, quarantined, sealed or purged file. It decides nothing about sending: chat still checks each passage before cloud AI gets it.
- **Narrowing and the meaning index (`services/search_filters.py`):** filters (project, category with its subcategories, file type, date, watched folder, size) are conditions on every query of a search. The vector index picks its nearest rows before conditions apply, so when a filter or scope leaves up to 20,000 rows each is compared; above that the index looks further (`hnsw.ef_search`, and `hnsw.iterative_scan` where pgvector has it). Past a few passages of one file the meaning search looks again without it, and files are also found by their own vector, so one long file cannot take every place. Searches can be saved by name (`saved_searches`).
- **Checked answers (`modules/chat/checked.py`):** plain code reads every AI answer before it is shown or kept. A sentence without a source number that exists, or with a number, date or month its source does not hold, is removed and the screen says how many; with nothing left the next AI is asked, and at the end the passages are shown. "Not found in your files" is said only when no passage is close enough (no AI is then asked) or the AI says so itself. It does not prove that a sentence reads its source correctly.
- **Kept chats (`modules/chat/conversations.py`):** a chat is tied to one scope and kept until the owner deletes it. A follow-up is searched with the question before it, with no AI rewrite; earlier answers are shown to the AI without their source numbers, only to explain the question. Once a turn used something private (folder, category, content, or a passage past the first 24) the chat is answered on this computer to its end. Files of earlier turns are checked again before each question, so a later privacy change counts; a file that only waits to be read again keeps that turn here without marking the chat. Sealing or purging a file removes the answers that used it.
- **Show in folder (`services/folder_picker.py`):** the route takes a file id only, checks the file is inside its watched folder and starts a fixed program that selects it (Linux opens the folder). The file is never opened or run.
- **Hardware-Adaptive Worker & Hybrid Search (`workers/gpu_service.py`, `app/modules/search`, `text_search.py`):**
  - CUDA: resident `BAAI/bge-m3` FP16 (`~1.5 GB` VRAM) + `_heavy_lock`-guarded `Docling` OCR / `faster-whisper` with idle eviction (`GPU_IDLE_UNLOAD_SECONDS=120`).
  - CPU fallback: `intfloat/multilingual-e5-small` ONNX or keyword-only search, Windows OCR / Tesseract, `faster-whisper` `small`/`base` (30 min cap).
  - Search combines active-model `pgvector` cosine distance and full-text word ranking via Reciprocal Rank Fusion (`k = 60`).
- **LangGraph, Privacy & Cost Guard (`app/modules/sorting/`, `services/privacy.py`, `cost_guard.py`, `cloud_door.py`, `llm_clients.py`):**
  - Uses `AsyncPostgresSaver` keyed by `thread_id = "asset-{asset_id}-{rand8}"`.
  - Sorting chain: `SmartRule` → privacy gate → Redis sort cache (30 days; a private file takes only a saved local answer) → Claude Haiku (primary) → DeepSeek (backup) → local AI (always `LINK` proposal) → quick guess (capped `0.80`) → `INBOX`.
  - Folder privacy is changed in the folder's Settings (allowing cloud AI asks first). Making a folder private withdraws its waiting and approved cloud sends, no new send is asked for or approved for it, and a sort already under way looks again before it calls a cloud model (`send_gate.py`).
  - Names of private projects and categories are left out of cloud requests, the digest's AI recap included (`private_targets`: a sensitive or sensitive-sounding category or one under it; a project with such words, a folder inside a local-only one, or a linked file that is local-only, reads as private or is in a private category). The sort on this PC sees every name; with no name left, no cloud model is asked.
  - A consented picture is sent as pixels only (shrunk); none of the text stored inside the file goes with it.
  - `cost_guard.py` enforces `DAILY_API_SPEND_CAP_USD` and logs token usage in `api_usage_logs`.
  - While a file is read, a separate process also reads all of it (`services/readers/`) and the result is kept on its row: private content found, anything left out, the reader version and the fingerprint of the bytes read (`services/read_result.py`). Text from a file goes to a cloud model, and a file is uploaded, only with a current result that found nothing private and left nothing out (for text, a skipped picture, attachment or macro is allowed); a file never read so, or changed since, stays on this computer. Older files are read again in the background, and the Cloud screen can read one at once. A PDF page with no text, or with a large picture, is drawn (`pypdfium2`, at most 4,000 pixels a side, one page at a time in that process) and read by Windows' text reader or Tesseract (`services/readers/scan.py`): at most 20 pages and 150 seconds a file. A page counts as read only when the reader says it is sure of it (mean 90 or more, no word under 60): a page past a limit, doubted or giving nothing counts as missing, so nothing of the file is sent, though what was read is still searched and checked. Windows' reader does not say how sure it is, so its pages always count as missing. A page read this way can go with the text, but the file never counts as read in full for an upload. The private check also runs with line breaks taken out. Pictures and sound have no such reader yet: the rules for text read by OCR or from speech apply to them. An upload sends a private copy that was hashed after it was made.
  - `cloud_door.py` is the only place anything is sent to a cloud model: it refuses without the privacy gate's answer (`GateAnswer`), reads the words in the request once more, takes a picture only if it was checked, reserves the cost (estimated from the request's bytes), never sends again by itself, reaches DeepSeek only over https, and keeps at most 2 calls in flight per process.
  - A file is private when its record's folder is private or any private folder holds its path (`privacy.in_private_folder`). The cloud door asks the database about the files of a request again before sending. A file whose path leaves a private folder is given to that folder's record (`privacy.keep_private_after_move`), so it stays private.
  - `sent_log.py` keeps the record of what left this PC (`sent_records`): each cloud AI call, cloud upload and backup to a place off this PC gets a row before it is sent, completed after. File names only, never a folder, content or question.
  - `activity.py` writes the activity log (`activity_events`): one entry for every change request, background job, and start and stop of a part, whatever route or job it is, with who, when, result, duration and ids only. Never content, names, paths, search words, questions, keys or request bodies; names are looked up when the Audit page is shown. A timed job that found nothing is counted per hour. A failed write never stops the action. Kept 12 months on this PC. `audit_logs`, which undo uses, is separate.

---

## 3. Module Map

The backend is one program: a core, one adapter around each outside tool, feature modules, and the entry points that put them together. The exact files of each group are listed in [`backend/importlinter.toml`](../backend/importlinter.toml), and `lint-imports` (full CI) enforces who may import whom.

| Group | May import | Never imports |
| --- | --- | --- |
| **Core** (safety and the catalogue) | core, adapters | feature modules, entry points |
| **Adapters** (one outside tool each) | core, other adapters | feature modules, entry points |
| **Feature modules** | core, adapters, their own files | another feature module, entry points |
| **Entry points** (assemble the app) | anything | |

**Core** owns:

| Part | What it owns (`app/services` unless named) |
| --- | --- |
| Settings | `app/config.py`, `runtime_settings`, `api_keys`, `secret_store` |
| Data | `app/db` (all tables, the session, default categories) |
| File catalogue | `ingestion`, `hashing`, `extractors`, `text_search`, watched folders (`folder_guard`, `root_marker`, `root_removal`, `relocate`, `folder_records`, `intake`, `intake_release`, `cloud_check`), `storage_volumes`, `storage_places` (backup place, cloud-synced folders) |
| Reading files | `asset_files` (containment check, diff) |
| Safe mover and quarantine | `executor`, `quarantine_purge` (queue, only-copy warnings, purge) |
| Approvals | `approvals` (carrying out an approved proposal), `move_sets` (the list of waiting moves) |
| Privacy gate and spending guard | `privacy`, `cost_guard` |
| Jobs and events | `workload`, `gpu_jobs`, `event_bus`, `app/event_loop.py` |
| This computer and wiring | `hardware` (memory and graphics card), `app/links.py` (below) |
| Upkeep | `incidents`, `retention`, `database_copy` (verified database dump), `data_move`, `app_control` |
| Another computer, going back, help | `new_pc`, `find_folder`, `go_back`, `diagnostics` |

Approvals and the quarantine purge are core duties and not part of a feature, because a feature can be switched off and a safety part cannot. The sorting workflow (`app/modules/sorting`) still pauses for the owner's answer, then calls `approvals` to carry it out.

**Links.** Where one part needs something from a part it may not import, it asks a typed, named link in `app/links.py`, and `app/module_registry.py` fills every link in `fill_links()`, which the API and the worker call when they start. An empty link raises. A link does not check the module switches; the caller does.

**Adapters:** cloud AI (`cloud_door`, `llm_clients`), Ollama (`local_ai`, `local_vlm_client`), database runtime (`local_runtime`, `local_setup`), search models (`embeddings`, `model_store`), OCR (`ocr`), transcription (`transcription`), model memory (`app/workers/gpu_service.py`), the job queue (`job_queue`), restic (`restic`), rclone (`rclone`, listing and single-file copies; no sync, move, delete or purge). `tool_output` keeps secrets out of what restic and rclone failures show.

**Module registry:** `app/module_registry.py` names each feature module's routes, background jobs and direct calls from background work; everything else is always on. The switched-off modules are one `app_settings` row (`app/services/module_state.py`): their routes answer 409, their jobs do nothing, and callers outside them leave them alone. A row that cannot be read is never taken as on. A step left out for a file is remembered on the file (`assets.skipped_steps`), and `catch_up_skipped_steps_job` does it a little at a time when the module is on again. `PUT /api/modules/{module_key}` switches one and writes an audit entry; a feature that needs another goes off, or comes on, with it only when the request says so. Switching the vault off locks it. The screens switch features on their Features page, and leave out the menu entries and cards of those that are off; unlocking the vault and testing existing backups stay ([decision record](adr/0007-module-registry-and-switches.md)).

**Feature modules** (a moved module is one package, `app/modules/<name>`; the others still have their router in `app/api` and their code in `app/services`):

| Module | What it owns |
| --- | --- |
| Duplicates | exact and near duplicates, the nightly sweep, comparison |
| Sorting | `app/modules/sorting`: the LangGraph workflow, classification, the sort cache, its route |
| Rules | `app/modules/rules`: rules learned from the owner's corrections, their routes |
| Vault | sealed private files |
| Backups | backup runs, schedules, the backup place |
| Cloud storage | `app/modules/cloud_storage`: cloud offload and reconciliation, storage analytics, their routes |
| Expiry dates | document expiry and reminders |
| Search | the search route |
| Chat | chat over your files and its cache |
| Timeline | project timeline, weekly digest, project health |
| System check | system check, add-ons, command-line audits |

**Moving a module into its package** (3D), one module and one merge at a time, because each edits `importlinter.toml`:

1. Make `app/modules/<name>/` (the registry key with underscores) with an empty `__init__.py`, and `git mv` the files in. One router is `routes.py`; two or more are `routes_<topic>.py`.
2. Change only import lines and leave no forwarding file behind. Also look for the old names written as text: test patches, per-file tool settings, the registry's `file` paths, CI scripts and docs. Queue job names never change, or jobs waiting during an update are lost. A path built from `__file__` changes with the folder depth, so use `REPO_ROOT`. Saved data can hold Python module paths too: a LangGraph checkpoint stores the path of a class or enum kept in its state, so moving one needs a test with a checkpoint written before the move (the `update_from` run in CI does this for a waiting approval).
3. In `importlinter.toml` the old names become one entry, `app.modules.<name>`, in every contract.
4. A pure move leaves `openapi.json` unchanged and tests changed only in their imports. "Moved" and "changed" go in separate commits.

**Moving from the clone:** an installed app with no database first asks whether to bring an old copy's data. While that is open the supervisor runs only the move part (`app/move_api.py`: no database, `/api/move` and the screen, this computer only), which drives `services/folder_move.py`; when the copy is made and checked, or the person starts fresh, the app starts. A cancelled move's half copy is never started on, and an update is refused while a move is open. The screen (`frontend/src/components/MoveGate.tsx`) stands in place of the app while `/api/health` says `moving`. The copy is then started with nothing that writes (no worker, no watcher, change requests refused) and the person accepts it or goes back (`/api/move/check`, `accept`, `cancel` in `api/routes_move.py`), after which the app writes `restart.request` and the supervisor starts it again. A finished copy whose old folder cannot be reached may be kept without it, after a warning; the old folder is marked as moved when it comes back. Where both copies use one database folder, the move part asks first, because that start ends cancelling.

**Versions:** the version is written only in `backend/pyproject.toml` (the installed app has it in `installed.json`; `app/version.py` reads either). It is three numbers: the first for a change that cannot be gone back from by itself, the second when the database changes, the third for everything else. It is raised only in a release pull request, which also puts 3 to 6 plain lines about the release at the top of `backend/app/release_notes.txt`, keeping the earlier ones (`python -m tools.release.rules` checks this, and CI runs it on every pull request). Before an update the app reads those lines, and whether the database changes, from inside the package (`about_package`).

**Another computer, going back, and help:**

- **Verified backup** (`modules/backups/verified.py`): a plain copy compared with the originals, a restic snapshot that a later check covered, or a restore drill that read files back. The quick restore test proves the database copy only. Damage found withdraws the backups at that place until a test that reads what was damaged passes there.
- **Opening another computer's backup** (`modules/backups/other_computer.py`): the backup is only read, with restic run `--no-lock` and nothing written below the place picked. The recovery key is typed, goes to restic in its environment only, is never logged, and is kept only after it has opened the backup.
- **Loading its database** (`services/new_pc.py`, `new_pc_steps.py`): the app asks for a restart and the supervisor loads the copy before anything else reads the database. It is refused when this computer already watches a folder or lists a file. Everything that could act on the other computer's word is switched off before the copy becomes the live database, and the empty one it replaces is kept.
- **Finding a folder again** (`services/find_folder.py`): the person picks it, its files are compared with the records by place and size and a sample by SHA-256, and only a yes to those numbers writes a new marker.
- **Going back after an update, git install** (`services/go_back.py`, `scripts/go_back.py`; [`SETUP.md`](SETUP.md#going-back-after-an-update-git-install)).
- **Diagnostics file** (`services/diagnostics.py`): built from a list, never by cleaning text, so no file, folder or project name, path, search word or key can be in it. Nothing is sent; the owner saves it.

**Entry points:** `app/main.py`, the shared routers in `app/api` (and `schemas.py`), `app/workers/arq_worker.py` (registers every job and schedule), `app/watcher` and `app/supervisor` (standard library and `app/paths.py` only; both launchers run the app through it). The supervisor holds one lock per data folder, and nothing it starts outlives it: on Windows it and everything it starts are in one job (Ollama leaves it), on Linux each program it starts is signalled when it dies (the database shuts down fast, Redis saves and leaves). Its own parts run through `app/run_part.py`: asked to stop by closing their input, the API finishes the requests under way, the worker takes no new job and the watcher sends on nothing new, and each says in `.solid_runtime/status/` that it is alive and what it is finishing (`app/part_status.py`). A stop waits up to two minutes for a request that changes something and for a backup the worker is running; any other job may be cut off after 20 seconds and runs again. An API that does not answer but says it is in such a request is never called hung; the person can still stop the app. `python scripts/run_app.py start` does the work before a start in the usual scripts (`refresh_libs.py`, which an installed app skips; `local_services.py prepare`; then `migrate.py` once the database is up); `stop` asks a running app to stop. After an update the new version is first started in check mode (`run_app.py part api --port N --check`): the API alone, whose start does nothing, which answers only `/api/health` (503 unless the database and Redis are well) and the screen, refuses every other address, and imports the worker and the watcher to see that they load. It changes nothing in the database or a watched folder. A part that refuses to run is not started again, and a refusal raised while the app is imported is caught by `scripts/run_app.py`. On Windows the browser window is started outside the job, so it stays when the app stops. `start.ps1` runs the supervisor with the Python the environment was made from (`__PYVENV_LAUNCHER__`), because the environment's own `python.exe` is ended by Windows the moment the console window is closed. When the window is closed, or the person signs out or shuts down, Windows gives a few seconds: the app's parts are asked to stop together, then the database and Redis; a part still finishing work on a file keeps the database to the end, and what is cut off the database recovers at the next start (`app/supervisor/ending.py`). After a sleep every part gets its full time again. Each minute the supervisor asks for the free space of the drives the app writes to (its data, logs, database and Redis): below 1 GB it warns; below 200 MB it stops the worker and the watcher, which write on their own, and starts them again from 400 MB, without counting a failure. It notes a stop for a full drive in `.solid_runtime/status/`, and the Command Center says so until there is room. The database and the screen stay up and nothing is deleted. PostgreSQL's programs fail on some letters outside English, so on Windows every path given to them goes through `postgres_path` (`local_runtime.py`): the short (8.3) name, worked out each time and never stored. `stop.ps1` asks the running app to stop, and closes by force only what an older launcher started or an app that will not stop. Each part's output goes to its own log, which starts a new file each day and at 10 MB and keeps old ones for two weeks, twenty at most (the database's own log on Windows only at a start). The API, worker and watcher write one line format (`app/log_lines.py`: time, level, part, the activity log's request or job number, logger, words). The app's own lines are written from INFO up, other libraries' from warnings up. A line holds no folder or file path, private number, search words, job arguments or results, or database values. That includes errors nothing caught and Python warnings; the database engine hides its parameters and PostgreSQL is started with `log_error_verbosity=terse`, so its log quotes no row values.

**Known exceptions.** Today's forbidden imports are listed by exact name under `ignored_imports`. The lists only shrink: a new forbidden import fails the check, so does an entry that no longer matches, and a test holds the total. A new file must be placed in a group before the tests pass.

**Outside the backend:** `backend/alembic` (migrations) and `backend/scripts`; `frontend/src` (React Control Center: `pages`, `components`, `api`); `tools` and `tests` (repo command-line tools). The boundary check does not cover these.

---

## 4. Database Schema (`backend/app/db/models*.py`)

PostgreSQL 16 + `pgvector` (`alembic/versions/`):

The models are the list of tables: `backend/app/db/models.py` and the `models_*.py` beside it, one per area. CI checks that the database steps produce exactly them. What to know:

- The catalogue is `watched_roots`, `assets`, `asset_chunks` and the links to projects and categories.
- Nothing on disk changes without a row in `audit_logs`; `action_proposals` and `move_sets` hold what waits for the owner.
- LangGraph keeps its own checkpoint tables.

- **Default Categories (`seed.py`):** Sensitive (`is_sensitive=True`): `Finance`, `Identity`, `Health`; Standard: `Learning`, `Media`, `Home`.
- **Asset Lifecycle (`AssetStatus`):** `NEW` → `INDEXED` → `LINKED` or `INBOX` (plus `QUARANTINED`, `MISSING`, `ARCHIVED`, `ERROR`).

---

## 5. REST & WebSocket API

`backend/openapi.json` is the authoritative endpoint reference. The API serves no Swagger or ReDoc page.

- **Security guards:** `TrustedHostMiddleware` restricts HTTP to `localhost` / `127.0.0.1`; non-GET mutations require `X-Solid-Request: 1` (`403` otherwise); `POST /api/system/stop` requires `X-Solid-Confirm: stop`; `/ws/events` refuses foreign `Origin` headers.
- **Where the routes are:** `backend/app/api/` holds the core ones (folders, files, proposals, audit, system); each feature's own are in its package under `backend/app/modules/`. `backend/openapi.json` lists them all.
- **Add-ons:** a clone installs them into `backend/.venv`. An installed app (data folder outside the program) installs each into an environment of its own under `addons/` in the data folder, which sees the bundled libraries and is used only once its libraries have imported (`app/addon_env.py`), so an update of the program keeps it. After an update changes the app's version or its Python, the API checks each one again as it starts, without a download.

---

## 6. Configuration (`backend/app/config.py`, `.env.example`)

All runtime settings are centralized in `Settings` (`backend/app/config.py`) with defaults and placeholders in `.env.example` (never read `os.environ` ad hoc):
- **Infrastructure & Paths:** `DATABASE_URL`, `REDIS_URL`, `DATA_DIR`, `MODELS_DIR`, `AUTO_CREATE_TABLES_DEV`.
- **Where the app's own files live:** `backend/app/paths.py` decides it for `.env`, secrets, the database folder, logs, models and thumbnails; a clone keeps them inside the program folder. An installed app (marked by `installed.json` in its program folder, written only by the build) keeps them in `%LOCALAPPDATA%\SolidEngineData`, and does not start when it cannot tell. Code asks there and does not work a place out for itself.
- **Updating the installed app** (`app/update_run.py`, `app/updater.py`): `run_app.py update <package> <SHA-256>`, with a package file the person has; nothing is fetched. Before anything stops it checks the fingerprint, that the version is higher (the three numbers in `pyproject.toml`, raised for each release) and that the running version's package is still there to go back to. Both packages are kept in the data folder. The database is copied, `Update.exe` swaps the program, and the next start runs the new database steps and starts the API in check mode, which changes nothing; if not, it swaps back, puts the old database back and tells the person once. A full drive or a file that changes after it was checked stops the update before it starts. The same update is offered on the System Check screen (`api/routes_update.py`, `UpdateCard.tsx`): the person picks the file and gives its fingerprint, sees both versions, the release lines and whether the database changes, and starts it. It is refused while a backup, a file move or a data move is under way. The API only leaves a request and asks the app to stop; the supervisor runs the update and starts the app again if nothing changed. The old package is removed a week after the new version was accepted.
- **The installed app's own places:** an installed app treats its whole install folder (the parent of `current`, which uninstalling removes) as its own: it cannot be watched or used for backups. It also refuses to move its database.
- **Release build** (`.github/workflows/release.yml`, `.github/scripts/release_windows.py`): run by hand on the tag of a release, on `main`, whose notes start with that version. It builds the installer's folder twice, fails if a file differs, packs it, starts that build and installs that `Setup.exe` (the same two tests a pull request's build passes), and prints the fingerprints of `Setup.exe` and of the package, which the update card asks for. It then puts `Setup.exe`, the package, their fingerprint files and the list of files into a draft release, which only people who can change the repository see; it signs and publishes nothing, and stops when the tag already has a release or draft.
- **The installer's folder:** `.github/scripts/build_windows.py` builds it on Windows from a pinned Python (ADR 0012), the libraries in `requirements-bundle.txt` and the app's tracked files, and fails unless the folder passes its checks. It also holds the pinned PostgreSQL, pgvector and Redis under `bundled/`, which an installed app uses instead of downloading, and `LICENSES.txt`, made by `licence_file.py`. A DLL counts as there only where Windows would look for it. `SolidEngine.exe` (`packaging/launcher/launcher.c`, built by the same script) is what shortcuts and the installer run: it starts the bundled Python by its full path, and passes on only `--no-window`. Uninstalling ends the running app at once (Velopack ends every program in the folder first); the database recovers and a cut-off move is settled at the next start. `smoke_windows.py` then starts a copy through it with no internet and only the Windows folders on PATH, reads a file and stops it, and fails if anything was written into the program folder.
- **Moving those files to a data folder** (installed app, being built): `backend/app/move_state.py` holds the two files that say how far a move got, a marker in the copy being moved from and a journal in the new folder. In a marked copy the database, the update, the API, the worker and the watcher do not start, also when started by hand, and `python scripts/local_services.py cancel-move` takes a move back while that is still possible. Worker and watcher also wait until a move is finished, and until then the API's start leaves out what writes and it takes no change requests except accepting or cancelling; after accepting it takes none until it has been started again. The folder guard and the backup place refuse the copy left behind. The move itself is `services/folder_move.py`: it copies (database, queue, secrets, `.env`, thumbnails, models if wanted), checks the copy by hashes and then by starting it, and switches; the clone is never changed apart from the marker, and every step can be cut off and taken up again or cancelled.
- **Cloud & Local AI:** `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `DAILY_API_SPEND_CAP_USD`, `ENABLE_LOCAL_GPU`, `GPU_IDLE_UNLOAD_SECONDS`, `OLLAMA_BASE_URL` (this computer only), `LOCAL_VLM_MODEL`, `LOCAL_TEXT_MODEL`, `LOCAL_VLM_KEEP_ALIVE`.
- **Privacy, Safety & Retention:** `PRIVATE_CATEGORIES_STAY_LOCAL`, `CLOUD_CONSENT_MIN_TEXT_CHARS`, `QUARANTINE_MIN_AGE_DAYS`, `PROPOSAL_EXPIRY_DAYS`, `INCIDENT_RETENTION_DAYS`, `CHECKPOINT_RETENTION_DAYS`, `USAGE_DETAIL_RETENTION_DAYS`, `STALE_ASSET_MINUTES`, `READ_ONLINE_ONLY_FILES`, `BACKUP_INCLUDE_QUARANTINE`. A file may be purged only after `QUARANTINE_MIN_AGE_DAYS` in quarantine, counted from the day it was set aside (`assets.quarantined_at`); without that date it is never purged. A quarantine purge shows a preview first, and a cloud-offloaded file is purged only after its cloud copy is re-checked against the checksum recorded at offload; if the cloud cannot be reached, differs or has no checksum of the same kind, the file is left out. The quarantined file itself is read again right before it is removed and kept if it is not what the cloud holds, and a warned file that changed after its warning was shown is kept until it is shown again. A cloud is a name `rclone listremotes` gives, written one way (no spaces or colon at the end); a drive letter, or a name of kind `local` or `alias`, is never sent a file or relied on to free space. A first upload asks rclone to replace nothing (`--ignore-existing --immutable`) and then looks at what is there. Tried with rclone 1.60.1 against a local folder: `--immutable` alone did not stop `copyto` replacing a different file; `--ignore-existing` rests on rclone's documentation and has not been run. A purge warns unless another file with the same `sha256` is on disk outside every quarantine (the preview compares its size and time with the last scan, the purge reads it again), and deletes a warned file only when the owner was shown the warning. Each delete is recorded before it happens and after. The vault seals with a passphrase that opens a sealed file (the newest 5 are tried) or, if it opens none, has been typed the same twice. It is held in memory only, and the lists of what is in the vault are answered only while it is unlocked. Sealing or purging a file also removes what was taken from it (`services/forget.py`: passages, preview, summary, search numbers, tags, the expiry passage, thumbnail, stopped sorting runs, cached answers); its name, expiry date and audit entries stay, and database copies made earlier still hold the text. Search, chat and the cloud checks leave archived files out. A file restored to its old place is read again as a new file. The API cleans files sealed by an earlier version when it starts. When a file is sealed in the vault, its readable original is kept for `VAULT_ORIGINAL_HOLD_DAYS` (7) on this computer only: no new backup takes `.solid_quarantine/vault_originals`, and the sealed copy is what is backed up; while the vault is unlocked the vault page can list readable copies that earlier plain backups still hold in this install's folder at the chosen place (the old path, the set-aside originals, earlier versions) and deletes the ticked ones after a second click, each only if the sealed copy opens and is in the backup too, with an audit entry before and after; after that the vault page offers to remove it, and only a second click does it (never automatic). It is removed only if it is still the file that was sealed and the sealed copy is unchanged and, for AES, opens with the unlocked passphrase. That check writes a readable temporary file in the vault folder; one left by a power cut is removed when the API next starts.

---

## 7. Web Control Center (`frontend/`)

Built by the launchers into `frontend/dist` and served by the API on `http://localhost:8000` (`app/screens.py`: the page, `assets/` and the public files, nothing else). The page is sent with a content policy that lets it load and talk to nothing but the app. Development uses Vite on `:5173` (`npm run dev`, which passes `/api` and `/ws` on). It has `⌘K` `CommandPalette`, global `ErrorBoundary`, and `X-Solid-Request: 1` injected via `api/requestGuard.ts`:
- **Command Center (`DashboardPage.tsx`):** setup/DB-place/relocation prompts, Stop app, system alerts, drives/backups/watchdog overview, VRAM + spend pod, renewal alerts, watched folders (`local_only`, `sync_warning`, `work_level`).
- **Frame (`App.tsx`):** shows which computer this is (`computer_name()` in `config.py`, sent with `/api/health`, never to the cloud), and covers the page with "Solid Engine is not running" when nothing answers.
- **Projects & Hub (`HubPage.tsx`):** hybrid search, projects, categories, timeline digests, Inbox linking.
- **Inbox & Smart Rules (`InboxAuditPage.tsx`):** "Needs your OK" cloud-consent list, HITL proposals (with `OUT_OF_DATE`/`EXPIRED` + "Sort again"), SmartRules + dry-run simulation, `AuditLog` + 1-click Rollback.
- **Operations & System Views:** `DuplicatesPage.tsx` (diff + quarantine), `CloudReconciliationPanel.tsx`, `PersonalVaultPanel.tsx`, `StorageQuarantinePanel.tsx`, `DrivesPage.tsx`, `GpuPipelinePage.tsx` (`PRIVATE_CATEGORIES_STAY_LOCAL` + spend cap), `BackupsPage.tsx` (backup target, restic, DB restore check, schedules), `SystemCheckPage.tsx` (module levels + add-on installs).

---

## 8. Running, Testing & Crash Reporting

- **Install & run:** [`SETUP.md`](SETUP.md). **Pre-merge checks & CI:** [`AGENTS.md` §7](../AGENTS.md#7-checks) (full CI runs daily on `main` and on demand; PRs run `check_pr_rules.py`).
- **After a cloud outage:** a file the app sorted by itself because the cloud AI did not answer is marked, and sorted again while it is still unanswered: one file tries first (at most hourly), a few more once the cloud answers, a tried file goes to the back, a refusal counts as an answer, and a file that failed three times while the cloud was working keeps the app's own answer (a try stopped by the daily limit does not count). The privacy gate and the daily limit are asked again by the job.
- **After a crash:** a worker that is the only one (a database lock it holds while it lives, `app/workers/only_worker.py`) frees at its start the jobs a dead worker was in the middle of, so they run again at once; a job that had begun three times is not run again and is shown.
- **Anti-loop guarantees:** ARQ jobs retry up to 3 times (`30s`, `2m`) before `AssetStatus.ERROR`; `stale_asset_sweep_job` runs every 30 min (`STALE_ASSET_MINUTES=120`) for lost sorts; a reading that began three times and never ended ends as `ERROR` (only a crash or a kill counts, not a stop or a cancelled job); watcher uses mandatory `.solid_*` ignores + per-path failure cooldowns; LangGraph is acyclic with `recursion_limit`; `services/incidents.py` tracks DB/Redis/GPU outages (one incident each) and open breakers pause work: a database-outage failure re-queues the job after 60 s instead of failing the file, jobs defer 60 s while Redis is open, GPU OCR returns no text while open.
- **Waiting and late work:** a queued job may wait 90 days past its due time, so a computer left off keeps its queue. Timed runs of every few minutes that were missed fold into one (the nightly ones are caught up instead). A sort owed to an approved cloud send stays marked on the file until it has run, and the catch-up queues it again if the job is lost. When it runs, the switches, privacy rules and daily cap apply as for any sort, and the approval holds only for the file as it was when the question was asked. A queued sort also follows the folder's setting of today, and a file waiting to be read is not sent to a cloud service. Waiting is not being stuck: the stale sweep never touches a file waiting to be read or with a sort in the queue, however long it waits. It queues a sort that has no job left once more, under the same pause, busy, battery and schedule checks as reading, and marks `ERROR` only if that one is lost too.
- **3-Layer Crash Reporting:**
  1. **PostgreSQL (`system_incidents`):** surfaced via `GET /api/incidents`, `POST /api/incidents/{id}/resolve`, and `POST /api/incidents/{id}/retry` (resolved incidents cleaned after 90 days).
  2. **Offline Fallback (`.solid_cache/logs/crash_report.jsonl`):** rotating redacted JSON-lines written even when DB/API is unreachable.
  3. **Control Center UI:** global `ErrorBoundary`, top alert banner, and 1-click **Copy Bug Report** (secrets and sensitive previews stripped).

---

## 9. Threat model

What an attacker or a mistake could do, and what stops it. Grouped with [STRIDE](https://learn.microsoft.com/en-us/azure/security/develop/threat-modeling-tool-threats): spoofing (S), tampering (T), repudiation (R), information disclosure (I), denial of service (D), elevation of privilege (E). "Rule" means a safety rule in [`AGENTS.md` §8](../AGENTS.md#8-safety-invariants-never-weaken-these).

**What is protected:** the owner's files, the text of private files, API keys and passwords, the cloud budget, and the catalogue with its audit log.

**Trust boundaries:** web pages open in the browser, other computers, the cloud services, downloaded software, and the contents of files (a file may be written to mislead) are not trusted. The owner and the Windows or Linux account the app runs under are.

| Threat | STRIDE | What stops it | Limit |
| --- | --- | --- | --- |
| A web page the owner visits tries to change something through the local API | T, E | Change requests need the `X-Solid-Request` header, which another site cannot send; the host check refuses rebound host names; the live feed refuses foreign origins | Guards in `backend/app/main.py`, not a numbered rule |
| Another computer on the network connects | S, I | The app's servers, database and Redis listen on this computer only | An external database set in `.env` is the owner's responsibility |
| Another program or user on this computer uses the API, database or Redis | S, T, I | The database asks for a password | The app has no login: it is built for one user ([`ENGINEERING.md`](ENGINEERING.md#anti-bloat-architectural-guardrails)). A new install makes its own database and Redis passwords; an install that already had a database keeps its password |
| Text from a private file is sent to a cloud AI | I | Rule 4: local-only folders, sensitive words, private categories, consent for unreadable images, file names without paths | Word patterns cannot recognise every private file |
| Text from a private file leaves the computer inside a backup | I | A cloud place gets the database and files only inside the encrypted restic repository | Plain copies that an earlier version put in the cloud stay until the owner removes them; the app reports them |
| A file's text steers the AI into a harmful suggestion | T, E | Rule 5: no file moves without approval. The AI's answer is checked: the target must exist and a folder must be inside a watched or project folder | A wrong link can be added without approval when the AI is confident |
| A bug or a wrong choice deletes or overwrites a file | T, D | Rule 1 (quarantine, not delete) and rule 2 (hash-checked moves that never overwrite) | A purge run by the owner is final |
| A file changes between the suggestion and the approval | T | Rule 2; the approval becomes `OUT_OF_DATE` | |
| Files renamed outside the app, or a drive unplugged, make records vanish | D | Rule 3: marked missing, never purged, and matched again by hash | Files that were never read have no hash |
| The wrong folder is scanned, or the app watches its own files | T, D | Rule 8: folder guard, ignored `.solid_*` folders, signed folder marker | |
| Cloud costs run away | D | Rule 6: daily cap, cost reserved or checked before each call | The cap is as good as the price table in `cost_guard.py` |
| Heavy models exhaust memory | D | Rule 7: one heavy model at a time | |
| API keys are read from disk | I | Windows encrypts saved keys with the user's login; Git ignores `.env` | Keys in `.env`, and saved keys on Linux and macOS, are not encrypted ([`SETUP.md`](SETUP.md)) |
| Secrets or private text end up in logs or bug reports | I | Incident messages are redacted before they are stored (`services/incidents.py`) | Redaction works on known patterns |
| A PC or drive is lost or stolen | I | Files sealed in the vault are encrypted | Everything else relies on the computer's own disk encryption |
| A downloaded part is tampered with | T, E | The Redis build is hash-checked; add-on and model downloads need the owner's OK | Python and npm packages come from their public registries |
| Nobody can tell what changed a file | R | Every move and quarantine is in the audit log, which is never cleaned | |
