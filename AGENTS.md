# AGENTS.md: how we work

The rules for everyone who changes this repo: people and every AI agent (Claude, Codex, Antigravity, Copilot or any other).
Claude Code loads this file through `CLAUDE.md`. Read it at the start of every session; it is short on purpose.

## 1. Where things live

| File | Its one job | Who updates it |
| --- | --- | --- |
| `STATUS.md` | Live snapshot: Now, latest checks, owner decisions (no duplicate Built/Known gaps lists). Notion mirrors only its Plan progress table. | When Now, checks, or decisions change |
| `AGENTS.md` (this file) | How we work, rules, and sole home of safety invariants | Only when the owner changes a rule |
| `README.md` | What the app is, Windows quick start, where each doc lives | When setup or the doc list changes |
| `docs/SETUP.md` | Installing and running; requirements, models, optional tools | When requirements or the launcher change |
| `docs/ARCHITECTURE.md` | How the app works: pipeline, module boundaries, contracts (no folder trees or counts) | When core architecture changes |
| `docs/ENGINEERING.md` | Coding standards (links to `AGENTS.md` §8 for safety rules) | Rarely, with the owner's OK |
| `docs/adr/` | Decision records: why each major part was chosen, one short file each, from `template.md` | When a change adds, replaces or removes a major part of the stack |
| `docs/plans/` | `Updates-Planned.md` (pipeline + how) and `Updates-Completed.md` (when + how), 1 line per update | Every PR that finishes or adds an update |

**Anti-bloat doc rules:**
- CI (`check_pr_rules.py`) blocks new `.md` files outside the allowlist above (`README.md`, `AGENTS.md`, `CLAUDE.md`, `STATUS.md`, `docs/{SETUP,ARCHITECTURE,ENGINEERING}.md`, `docs/plans/Updates-{Planned,Completed}.md`, `docs/templates/*.example.md`, `docs/adr/*.md`, `tools/*/README.md`, `.github/*.md`, `.claude/agents/*.md`).
- Never hand-maintain folder trees, file counts, test counts, or full env-var/endpoint copies in docs — link to code or `/docs`.
- One fact, one place: pipeline/gaps live only in `docs/plans/Updates-Planned.md`, completed history only in `docs/plans/Updates-Completed.md`, safety invariants only in `AGENTS.md` §8, live snapshot & owner decisions only in `STATUS.md`.

Do not create new top-level docs or status files. If something does not fit a file above, ask the owner first.

**Docs are the final word.** When the docs and the code disagree about how the app behaves, change the code to match the docs (unless the owner decides the doc is wrong). Lists that only describe the code (tables, events, files, folder tree) are corrected in the docs. Owner decisions in `STATUS.md` win over other docs.

## 2. Start of every session: sync first

Agents work at different times and on different computers, so the copy on GitHub is the only one that counts. Before touching anything (PowerShell or bash; pushing and merging follow section 3):

```powershell
git fetch origin
git switch main
git pull --ff-only
```

- If `git status` shows uncommitted changes, or the pull refuses, **stop**: do not discard, reset or overwrite anything. Tell the owner what you found.
- Read `STATUS.md` (**Now** lists work in progress), `python -m tools.agent_board list`, and the [open pull requests](https://github.com/ahsanabdullah90/solid-engine/pulls). Do not start work someone else has claimed. Turn hooks on in any fresh clone with `python -m tools.agent_board install-hooks`.
- To continue an existing branch instead: `git switch <branch>` then `git pull`.

## 3. Doing the work

**Who does what.** The planner writes plans, keeps the queue of open work and directs; it never codes or runs work on a PC. Workers build what the queue lists under their name, in order, and start nothing that is not in it. The auditor reviews heavy work and audits finished phases, and changes nothing in the repository or live data. The coordinator carries messages. Nobody reviews their own work.

**Heavy work** is anything that involves losing, moving, deleting or corrupting data; backups or database changes; background jobs or locks; security, privacy or money; a bug with an unknown cause; several layers of the app, or more than about 8 source files. When in doubt, it is heavy. A worker who finds that a normal piece has become heavy stops and tells the planner.

1. **One branch per task:** `git switch -c <short-topic>` from the fresh `main`. One goal per branch.
2. **Claim it straight away:**
   > **Claim before you edit.** Before your first edit, run `python -m tools.agent_board claim --agent <you> --agent-name "<thread name>" --task "<task>" --areas <paths> --branch <branch>`. If it refuses, pick other work or wait. Run `python -m tools.agent_board beat` about hourly when you are not committing, `python -m tools.agent_board beat --state waiting` when you wait on the owner, and `python -m tools.agent_board release` when your work is merged or dropped. A claim silent for 2 hours goes to the planner to decide; on the planner's word, take over an amber claim with `python -m tools.agent_board takeover --id <id> --reason "<why>" --agent <you>`. Never edit the `agent-board` branch by hand.

   The board commands (`claim`, `beat`, `release`, `takeover`, `merge-lock`) push to the `agent-board` branch (full CLI reference and rules: [`tools/agent_board/README.md`](tools/agent_board/README.md)). The owner allows these without asking (2026-12-17). If GitHub cannot be reached, so a claim is impossible, put your task under **Now** in `STATUS.md` and commit with `git commit --no-verify` (the commit hook only checks for a claim).
3. **Small, signed-off commits** (section 4). Commit before you stop, even mid-task, so nothing is left uncommitted.
4. **Push without asking (owner rule, 2026-12-27).** The owner gave standing approval to push and merge. Push your own branch and open a pull request. Never force-push and never rebase.
5. **Review, check, merge.** Heavy work waits for the auditor's verdict: **pass**, **pass with follow-ups** (merge; the planner queues them) or **fix before merge**, which only the owner can overrule. A review request names the branch, base commit, changed files, test results and diff. Reviews the planner gave before this rule stay valid. Start the next piece while you wait. Then take in the latest `main`, write your line in `docs/plans/Updates-Completed.md` (section 5; in a conflict keep both sides), push and run the full check (section 7) **without** the merge lock. Whoever is ready first merges first, unless the queue says one waits for another. **Merge lock:** `python -m tools.agent_board merge-lock take --agent <you> --pr <N>`, confirm `main` has not changed since the check, merge the pull request with a merge commit (never squash or rebase), then `python -m tools.agent_board merge-lock release`. If `main` has changed, release the lock and check again; the second time, keep the lock through the check. If a check fails, release the lock and re-run only what failed; after two failed fixes, park the piece with its cause and take the next one. If `main` is broken, all merging stops, the worker who merged last undoes that merge with a new commit, and the planner is told.
6. **After the merge:** `git branch -d <short-topic>` and remove its worktree, so only `main` is left, with nothing uncommitted.

**Approvals.** Only the owner's own message is an approval, and it covers only what it names. No need to ask for: work in an approved plan, bug fixes, tests, docs, refactors that keep behaviour, merging once checks and review pass, and pushing. **Only the owner approves:** changes to the project instructions; new features or a bigger scope; new packages, paid services, spending and spending limits; permissions, security settings, credentials and keys; private files or paths going to a cloud service; anything that weakens a safety rule; permanently deleting real files or unmerged work; installing, removing or changing anything in Windows, shared Python or another project. Ask once, with the exact change, the risk and a recommendation. No answer means no: park that piece and take the next one.

**Live data** (the owner's files and the app's database on their PCs). Before any change to it, take a safety copy and confirm that it opens; the auditor checks the exact change and the copy before it runs. The planner approves a change that belongs to an approved plan and can be restored from that copy. **If data may be lost, private data may have leaked, or something changed that should not have:** stop all work that touches it, change nothing more, keep the evidence and tell the owner at once. Repairs start only after the owner says so.

**Stay inside this project.** Work only in this project's threads and files, this repository and its working copies, and Solid Engine's own install and data on the owner's PCs. Don't open, change, copy or delete anything of another project or the owner's work folders, and don't message or steer another project's threads. The owner's real files are for the app to handle as designed: don't browse them, and use made-up files in tests. Nothing from the owner's other folders goes to an AI model. Python, Windows, Postgres, Redis and other shared tools stay as they are without the owner's approval of the exact change. If a piece needs something from another project, stop it, say what is needed and from where, and carry on with other work. If the repository, folder or PC cannot be reached, stop and say so; never switch to another one.

**Work on the owner's PCs.** One worker at a time, named by the planner; it says when it starts and finishes. The installed app folder is only for running and updating the app. No tool that rewrites files runs outside a separate copy, and the planner reads any script that changes files before it runs. Compare the app folder and Python before and after.

## 4. Sign off every commit

Every commit message ends with a `Signed-off-by:` line naming who made the change. CI fails a pull request with an unsigned commit.

- **People:** `git commit -s` adds `Signed-off-by: Your Name <you@example.com>` from your git settings. Sign off before you push or merge: for the last commit not yet pushed, fix it with `git commit --amend -s --no-edit`. Once a commit is pushed, fixing its sign-off needs a rewrite and a force-push, which only the owner can approve, so ask the owner.
- **AI agents:** sign as the agent and name the person who asked:

  ```
  Signed-off-by: Claude Sonnet 5.5 (agent) <noreply@anthropic.com>
  Requested-by: <the person who asked for the change>
  ```

  Name your actual model (for example `Claude Opus 5.5 (agent)` or `Claude Sonnet 5.5 (agent)`). Other agents use their own name, such as `Codex (agent)`.

## 5. Update `Updates-Completed.md` and `STATUS.md`

CI fails a pull request that leaves both `docs/plans/Updates-Completed.md` and `STATUS.md` untouched.

- **`docs/plans/Updates-Completed.md`:** add one concise line (`| YYYY-MM-DD | ID / Area | What was done & how | branch |`, newest first) for every finished update. Move finished rows out of `docs/plans/Updates-Planned.md`.
- **`STATUS.md`:** update **Now**, check results, or owner decisions when they change (and `Last updated:` with the date and who you are). Do not duplicate completed rows or planned lists here.

## 6. Nothing tied to one computer; Windows first

The app must install and run from a fresh clone, in any folder, on any Windows 10/11 PC or laptop (`SolidEngine.bat`), and on Linux/macOS (`start.sh`).

| Kind | Where it goes | Committed? |
| --- | --- | --- |
| API keys, ports, database address, backup target | `.env` (copy of `.env.example`) | No |
| Notes about one computer (hardware, installed tools) | `.local/machine-notes.md` (template in `docs/templates/`) | No |
| Database, logs, models, caches, quarantine, vault | `.solid_runtime/`, `.solid_logs/`, `.solid_models/`, `.solid_cache/`, ... | No |
| Editor and AI tool settings | `.vscode/`, `.idea/`, `.claude/settings.local.json` | No |
| A new setting | `backend/app/config.py` with a safe default, plus a placeholder in `.env.example` | Yes |

- Never write an absolute path (`C:\Users\<name>\...`, `/home/<name>/...`), a username or hardware details into code or docs. Code builds paths from `REPO_ROOT` (`backend/app/config.py`) or from settings. CI rejects added home-folder paths outside the test folders.
- Commands in docs must work in Windows PowerShell; give the Linux/macOS form too when it differs. Use `pathlib`, not string paths.
- `.gitattributes` gives `.bat`/`.ps1` files Windows line endings; do not change `core.autocrlf`.

## 7. Checks

While building, run the tests of what you changed. Add a test only for a rule or bug that no existing test catches, and extend an existing test first. Never remove or weaken a test to make a check pass. Up to three finished small pieces may share one full check.

Run these before every merge into `main`, with `main` already taken into the branch. No second full check on `main` after the merge when the files are the same as those checked. Run them from the repo folder in Windows PowerShell (on Linux/macOS use `.venv/bin/...` and `npm`; at the repo root use `backend/.venv/bin/ruff` and `backend/.venv/bin/python -m pytest -q tests`). A pull request that changes only Markdown files needs just the rule check, the first command:

```powershell
python .github\scripts\check_pr_rules.py --base origin/main   # sign-off, STATUS.md, nothing machine-specific

.\backend\.venv\Scripts\ruff.exe check tools tests         # top-level tools and their tests
.\backend\.venv\Scripts\ruff.exe format --check tools tests
.\backend\.venv\Scripts\python.exe -m pytest -q tests

cd backend
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\ruff.exe format --check app tests scripts
.\.venv\Scripts\lint-imports.exe                   # module boundaries (importlinter.toml)
.\.venv\Scripts\python.exe -u scripts\run_all_checks.py

cd ..\frontend
npm.cmd run typecheck
npm.cmd test
npm.cmd run build
```

The database tests (`RUN_DB_TESTS=1`) need a disposable database whose name contains `test`. To save GitHub Actions minutes, CI does not run the full checks on every push: pull requests get only the quick rule check (sign-off, `STATUS.md`, nothing machine-specific), so run the checks above yourself. The full CI (Linux with a database, plus the non-database checks on Windows) runs once a day on `main` at 06:00 Pakistan time (skipped when `main` did not change), and on demand from the Actions tab (**CI**, **Run workflow**, pick a branch). Both include `python -m pytest -q tests`. A daily check reads that run and reports a failure to the Planner, which queues a fix chunk. In Claude Code you can ask the `tester` agent to run them. Report only results you actually ran.

## 8. Safety invariants (never weaken these)

Never weaken, bypass, or work around these core zero-loss and privacy guarantees:

1. **Zero Hard Deletes:**
   - Never call `os.remove()`, `Path.unlink()`, or `shutil.rmtree()` on user-tracked assets.
   - Always soft-delete via `SafeExecutor.quarantine_asset()` (`backend/app/services/executor.py`), which moves files into `<watched_root>/.solid_quarantine/YYYY-MM-DD/<asset_id>_<filename>` and records a reversible `AuditLog`.
   - The one exception is the owner's quarantine purge, which must show a warning naming any file whose quarantine copy is the only copy, respect a minimum age, and log every file it removes.
2. **Hash-Verified & Zero-Overwrite Moves:**
   - All physical disk moves must go through `SafeExecutor.move_asset()` (or `_verified_move()`), which computes SHA-256 before and after transfer, uses `_unique_destination()` to prevent overwrites, and uses an atomic `os.replace()` (or copy-verify-unlink `.solid_tmp` fallback across devices).
3. **Never Silently Purge Vanished Files:**
   - Missing files on disk must be marked `AssetStatus.MISSING` with `missing_since` timestamped (`reconciler.py` / `arq_worker.py`) so external moves/renames can be recovered via `sha256`.
4. **Strict Privacy Gate Enforcement:**
   - Any file inside a `WatchedRoot` with `local_only=True`, or flagged by `detect_sensitivity()` (`SENSITIVE_PATTERNS` in `backend/app/services/privacy.py`), must route exclusively to `local_classify_node` and must **never** be sent to DeepSeek, Claude, or any external network service.
   - The sensitivity check covers all the text that would be sent, not only its start.
   - An image or scan with no readable text cannot be checked, so it is never sent to the cloud without the owner's approval (a "Needs your OK" notification).
   - Full file paths never go to the cloud: only the file name.
   - Files linked to a sensitive category stay local while the owner's "private categories stay on this computer" setting is on (default on).
   - New watched folders start as `local_only`.
5. **Mandatory HITL Approval for Physical Disk Mutations:**
   - High-confidence metadata links (`AssetLink`) may apply automatically at `>= AUTO_LINK_CONFIDENCE_THRESHOLD`, but any AI-suggested physical disk move must create an `ActionProposal` and pause via LangGraph `interrupt()` in `hitl_approval_node` until approved via `POST /api/proposals/{proposal_id}/decide`, or as a line of a move set whose full list (file, hash, destination) the owner approved in one step. A move whose file or destination changed since the list was shown is not carried out. Each move of a list can be undone.
6. **Mandatory Cloud Spend Guard:**
   - Every cloud LLM call (`classify_with_deepseek`, `review_with_claude`, `compare_near_duplicates_with_claude`) must be within the daily cap and its cost recorded (`backend/app/services/cost_guard.py`). Preferred: `reserve_cloud_call` before the call (one database lock, so parallel calls cannot pass the cap together) and `settle_cloud_call` after with the real tokens; a failed call keeps its estimate because it may still be billed. Older call sites still use `can_spend_cloud` + `record_usage`.
7. **Heavy-Model Memory Safety (`LocalGpuManager`):**
   - Heavy GPU models (`Docling` OCR and `faster-whisper`) must remain guarded by `LocalGpuManager._heavy_lock` in `backend/app/workers/gpu_service.py` so they never load simultaneously, and workers must call `gpu_manager.maybe_evict_idle()` after processing.
8. **The app never watches itself:**
   - A watched folder can never be, contain or sit inside the app folder, the database folder, the models folder or the backup place.
   - The app's own folders (`.solid_*`) are always ignored, whatever a folder's ignore list says.
   - An unsafe folder already watched is paused at startup with a `ROOT_UNSAFE_PAUSED` incident; a folder whose signed marker is missing or foreign is not scanned (`ROOT_NOT_RECOGNISED`) until the owner takes that one folder up again after seeing how many files match.

Coding standards for the backend, frontend and tests are in [docs/ENGINEERING.md](docs/ENGINEERING.md).

## 9. Agent conduct

- **Inspect before editing:** read the target files and their callers first; follow existing conventions.
- **Minimal, scoped diffs:** no unrelated refactors, no new dependencies when existing ones cover the need.
- **Hand off cleanly:** leave `STATUS.md` saying what you did and what is next, and commit, so the next agent can continue (it reaches other computers once you push).
- **Zero fabrication:** report only paths, behaviour and command output you observed. If a tool is missing, say so instead of working around a safety check.
