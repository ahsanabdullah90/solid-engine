# AGENTS.md: how we work

The rules for everyone who changes this repo: people and every AI agent (Claude, Codex, Antigravity, Copilot or any other).
Claude Code loads this file through `CLAUDE.md`. Read it at the start of every session; it is short on purpose.

## 1. Where things live

| File | Its one job | Who updates it |
| --- | --- | --- |
| `STATUS.md` | Project state: Now, Built, Planned, owner decisions. The source of truth; Notion only mirrors it. | Every pull request |
| `AGENTS.md` (this file) | How we work and the rules | Only when the owner changes a rule |
| `README.md` | What the app is, Windows quick start, where each doc lives | When setup or the doc list changes |
| `docs/SETUP.md` | Installing and running; requirements, models, optional tools | When requirements or the launcher change |
| `docs/ARCHITECTURE.md` | How the app works: pipeline, database, API, settings, error handling | When endpoints, tables, graph nodes or settings change |
| `docs/ENGINEERING.md` | Coding standards | Rarely, with the owner's OK |
| `docs/plans/` | A design plan for each large step, written before building it | One new file per large step |
| `docs/history/` | Frozen records of earlier phases | Never |

Do not create new top-level docs or status files. If something does not fit a file above, ask the owner first.

## 2. Start of every session: sync first

Agents work at different times and on different computers, so the copy on GitHub is the only one that counts. Before touching anything (PowerShell or bash):

```powershell
git fetch origin
git switch main
git pull --ff-only
```

- If `git status` shows uncommitted changes, or the pull refuses, **stop**: do not discard, reset or overwrite anything. Tell the owner what you found.
- Read `STATUS.md` (**Now** lists work in progress), `python -m tools.agent_board list` (or the **Agents at work** Notion database), and the [open pull requests](https://github.com/ahsanabdullah90/solid-engine/pulls). Do not start work someone else has claimed. Turn hooks on in any fresh clone with `python -m tools.agent_board install-hooks`.
- To continue an existing branch instead: `git switch <branch>` then `git pull`.

## 3. Doing the work

1. **One branch per task:** `git switch -c <short-topic>` from the fresh `main`. One goal per branch.
2. **Claim it straight away:**
   > **Claim before you edit.** Before your first edit, run `python -m tools.agent_board claim --agent <you> --agent-name "<thread name>" --task "<task>" --areas <paths> --branch <branch>`. If it refuses, pick other work or wait. Run `python -m tools.agent_board beat` about hourly when you are not committing, `python -m tools.agent_board beat --state waiting` when you wait on the owner, and `python -m tools.agent_board release` when your work is merged or dropped. Take over only an amber claim, with `python -m tools.agent_board takeover --id <id> --reason "<why>" --agent <you>`. Never edit the `agent-board` branch by hand.

   Push your branch and open a **draft** pull request so remote collaborators see it too.
3. **Small, signed-off commits** (section 4). **Push before you stop**, even mid-task: work that exists on one computer only is invisible to everyone else.
4. **Before asking for review**, catch up with `main`: `git fetch origin`, then `git merge origin/main`, re-run the checks (section 7) and `git push` as normal. Never rebase or force-push. In a `STATUS.md` conflict, keep both sides.
5. **Finish:** turn your **Now** line into a **Built** row, mark the pull request ready for review and fill in its checklist. An agent may merge an approved PR: the PR of a queued chunk from an approved plan, with the checks green, plus an Auditor "pass" in `audit/pr-<N>.md` when it is a heavy chunk built by Worker 2 or 3. Merge through the merge lock, with a merge commit (never squash or rebase): `python -m tools.agent_board merge-lock take --agent <you> --pr <N>`, merge the latest `main` into the branch, run the full check (section 7), merge the PR on GitHub, then `python -m tools.agent_board merge-lock release --pr <N>`. If a check fails, release the lock while you fix it, and always release before parking. Anything else: the owner merges. Agents never push to `main`.
6. **After the merge:** `git switch main`, `git pull --ff-only`, `git branch -d <short-topic>`.

Ask the owner before new features, new dependencies, paid APIs, downloads or changes to live data.

## 4. Sign off every commit

Every commit message ends with a `Signed-off-by:` line naming who made the change. CI fails a pull request with an unsigned commit.

- **People:** `git commit -s` adds `Signed-off-by: Your Name <you@example.com>` from your git settings. Sign off before you push: for the last commit not yet pushed, fix it with `git commit --amend -s --no-edit`. Once a commit is pushed, fixing its sign-off needs a rewrite and a force-push, which only the owner can approve, so ask the owner.
- **AI agents:** sign as the agent and name the person who asked:

  ```
  Signed-off-by: Claude Sonnet 5.5 (agent) <noreply@anthropic.com>
  Requested-by: <the person who asked for the change>
  ```

  Name your actual model (for example `Claude Opus 5.5 (agent)` or `Claude Sonnet 5.5 (agent)`). Other agents use their own name, such as `Codex (agent)`.

## 5. Update STATUS.md in every pull request

CI fails a pull request that leaves `STATUS.md` untouched.

- **Now:** what is true right now: state of `main`, work in progress, latest check results.
- **Built:** one row per finished change, `| YYYY-MM-DD | What, in plain words | branch |`, newest first. Never remove rows.
- **Planned:** move finished items out, add new ones, record owner decisions.
- Update the `Last updated:` line with the date and who you are.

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

Run these before asking for review, from the repo folder in Windows PowerShell (on Linux/macOS use `.venv/bin/...` and `npm`; at the repo root use `backend/.venv/bin/ruff` and `backend/.venv/bin/python -m pytest -q tests`):

```powershell
python .github\scripts\check_pr_rules.py --base origin/main   # sign-off, STATUS.md, nothing machine-specific

.\backend\.venv\Scripts\ruff.exe check tools tests         # top-level tools and their tests
.\backend\.venv\Scripts\ruff.exe format --check tools tests
.\backend\.venv\Scripts\python.exe -m pytest -q tests

cd backend
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\ruff.exe format --check app tests scripts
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
2. **Hash-Verified & Zero-Overwrite Moves:**
   - All physical disk moves must go through `SafeExecutor.move_asset()` (or `_verified_move()`), which computes SHA-256 before and after transfer, uses `_unique_destination()` to prevent overwrites, and uses an atomic `os.replace()` (or copy-verify-unlink `.solid_tmp` fallback across devices).
3. **Never Silently Purge Vanished Files:**
   - Missing files on disk must be marked `AssetStatus.MISSING` with `missing_since` timestamped (`reconciler.py` / `arq_worker.py`) so external moves/renames can be recovered via `sha256`.
4. **Strict Privacy Gate Enforcement:**
   - Any file inside a `WatchedRoot` with `local_only=True`, or flagged by `detect_sensitivity()` (`SENSITIVE_PATTERNS` in `backend/app/graph/nodes.py`), must route exclusively to `local_classify_node` and must **never** be sent to DeepSeek, Claude, or any external network service.
5. **Mandatory HITL Approval for Physical Disk Mutations:**
   - High-confidence metadata links (`AssetLink`) may apply automatically at `>= AUTO_LINK_CONFIDENCE_THRESHOLD`, but any AI-suggested physical disk move must create an `ActionProposal` and pause via LangGraph `interrupt()` in `hitl_approval_node` until approved via `POST /api/proposals/{proposal_id}/decide`.
6. **Mandatory Cloud Spend Guard:**
   - Every cloud LLM call (`classify_with_deepseek`, `review_with_claude`, `compare_near_duplicates_with_claude`) must check `await can_spend_cloud(db)` beforehand and call `await record_usage(db, ...)` immediately afterward (`backend/app/services/cost_guard.py`).
7. **Heavy-Model Memory Safety (`LocalGpuManager`):**
   - Heavy GPU models (`Docling` OCR and `faster-whisper`) must remain guarded by `LocalGpuManager._heavy_lock` in `backend/app/workers/gpu_service.py` so they never load simultaneously, and workers must call `gpu_manager.maybe_evict_idle()` after processing.

Coding standards for the backend, frontend and tests are in [docs/ENGINEERING.md](docs/ENGINEERING.md).

## 9. Agent conduct

- **Inspect before editing:** read the target files and their callers first; follow existing conventions.
- **Minimal, scoped diffs:** no unrelated refactors, no new dependencies when existing ones cover the need.
- **Hand off cleanly:** leave `STATUS.md` saying what you did and what is next, and push, so the next agent on any computer can continue.
- **Zero fabrication:** report only paths, behaviour and command output you observed. If a tool is missing, say so instead of working around a safety check.
