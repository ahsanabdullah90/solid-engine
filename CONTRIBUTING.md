# Contributing to Solid Engine

These rules are the same for people and for AI agents. The short version is in [`AGENTS.md`](AGENTS.md) section 0.

## 1. Set up on any Windows PC or laptop

Install once (defaults are fine):

- [Git for Windows](https://git-scm.com/download/win)
- [Python 3.11 or newer](https://www.python.org/downloads/windows/) (tick **Add python.exe to PATH**)
- [Node.js 22 LTS](https://nodejs.org/)
- Docker is **not required**: the app runs its own PostgreSQL and Redis natively in `.solid_runtime/`.

Then, in PowerShell:

```powershell
git clone https://github.com/ahsanabdullah90/solid-engine.git
cd solid-engine
git config user.name  "Your Name"
git config user.email "you@example.com"
.\SolidEngine.bat
```

The first run creates `.env` from [`.env.example`](.env.example), the Python environment (`backend\.venv`) and `frontend\node_modules`. Put your own API keys in `.env`. It is git-ignored and stays on this computer.

You can clone the repo into any folder. Nothing in the code depends on a fixed path: paths are built from the repo folder (`REPO_ROOT` in `backend/app/config.py`) or come from `.env`.

Linux and macOS use `./start.sh` (no Docker required). See [`docs/LAUNCHER_GUIDE.md`](docs/LAUNCHER_GUIDE.md).

## 2. What stays on your computer

| Kind | Where it goes | Committed? |
| --- | --- | --- |
| API keys, ports, database address, backup target | `.env` (copy of `.env.example`) | No |
| Notes about this computer (hardware, installed tools) | `.local/machine-notes.md` (template: [`docs/templates/machine-notes.example.md`](docs/templates/machine-notes.example.md)) | No |
| Database, logs, models, caches, quarantine, vault | `.solid_runtime/`, `.solid_logs/`, `.solid_models/`, `.solid_cache/`, ... | No |
| Editor and AI tool settings | `.vscode/`, `.idea/`, `.claude/settings.local.json` | No |
| New setting | add it to `backend/app/config.py` with a safe default **and** a placeholder in `.env.example` | Yes |

Never write an absolute path such as `C:\Users\<name>\...` or `/home/<name>/...` into code or docs. CI rejects added lines with home-folder paths outside the test folders.

## 3. Branches and pull requests

1. Start from an up-to-date `main`: `git switch main`, `git pull`, `git switch -c <short-topic>`.
2. One goal per branch. Ask the owner first before new features, new dependencies, paid APIs, downloads or changes to live data.
3. Commit with a sign-off (section 4) and push the branch.
4. Open a pull request to `main` and fill in the template.
5. CI must pass. The owner merges. Agents never push to `main` and never merge their own pull request unless the owner says so.

## 4. Sign off every commit

Every commit message ends with a trailer that names who made the change, so we always know where a change came from.

- **People:** `git commit -s` adds `Signed-off-by: Your Name <you@example.com>` from your git settings. To fix the last commit: `git commit --amend -s --no-edit`. To fix every commit on your branch: `git rebase --signoff main`.
- **AI agents:** sign as the agent and name the person who asked, for example:

  ```
  Signed-off-by: Claude Opus 5.5 (agent) <noreply@anthropic.com>
  Requested-by: Ahsan Abdullah
  ```

  Other agents use their own name, such as `Codex (agent)` or `Antigravity (agent)`.

CI checks that every commit in a pull request (merge commits aside) has a `Signed-off-by: Name <email>` line.

## 5. Update STATUS.md in every pull request

[`STATUS.md`](STATUS.md) is the source of truth for project state; the Notion page mirrors it every morning.

- **Now:** what is true right now (state of `main`, work in progress, latest check results).
- **Built:** add one row for your change: `| YYYY-MM-DD | What, in plain words | branch |`. Newest first. Never remove rows.
- **Planned:** move finished items out, add new ones, record owner decisions.
- Update the `Last updated:` line with the date and who you are.

Larger steps also update `docs/PLANNED_UPGRADES.md` and the other docs listed in `AGENTS.md` section 1.

## 6. Checks

Run these before opening a pull request. In Windows PowerShell, from the repo folder:

```powershell
# Repository rules: sign-off, STATUS.md, nothing machine-specific
python .github\scripts\check_pr_rules.py --base origin/main

cd backend
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\ruff.exe format --check app tests scripts
.\.venv\Scripts\python.exe -u scripts\run_all_checks.py

cd ..\frontend
npm.cmd run typecheck
npm.cmd test
npm.cmd run build
```

On Linux/macOS use `.venv/bin/ruff`, `.venv/bin/python` and `npm`. The database tests (`RUN_DB_TESTS=1`) need a disposable database whose name contains `test`; see `docs/PLANNED_UPGRADES.md`. CI runs all of this on Linux and the non-database checks on Windows.

In Claude Code you can also ask the `tester` agent to run every check.

## 7. Line endings

`.gitattributes` keeps files as LF in the repo and checks out `.bat` and `.ps1` files with CRLF so Windows runs them correctly. You do not need to change `core.autocrlf`. If a file shows as fully changed after checkout, run `git add --renormalize .`.
