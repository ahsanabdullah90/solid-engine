# Live "Who Is Working on What" Board (`agent-board`) — Solid Engine

A zero-dependency multi-agent coordination board for **Solid Engine** (`ahsanabdullah90/solid-engine`) so multiple coding agents (Claude, Codex, Cursor, Antigravity, people) can work concurrently without overlapping files or merge conflicts.

## What it gives you

- A live list of who is working on what, on which branch and files, and since when, visible in git and in Notion within about a minute.
- A real lock: two agents can't claim the same files.
- It keeps working when an agent ignores the rule or crashes.
- No AI tokens to run, no paid services, no new dependencies.

## Settings (Solid Engine)

| Setting | Value |
|---|---|
| Repo | `ahsanabdullah90/solid-engine` |
| Default branch | `main` |
| Board branch (orphan, never merged) | `agent-board` |
| CLI command | `python -m tools.agent_board` |
| Runtime | Python 3.11+ stdlib only (3.12 in repo) |
| Script directory | `tools/agent_board/` |
| Hook setup | `python -m tools.agent_board install-hooks` (`git config core.hooksPath .githooks`) |
| Rules file | `AGENTS.md` (plus `CLAUDE.md` importing it) |
| Shared files (never a conflict) | `STATUS.md`, `docs/ARCHITECTURE.md`, `docs/SETUP.md`, `README.md` |
| Allowed agents | `Claude`, `Codex`, `Cursor`, `Antigravity`, `Human`, `Other` |
| Amber after (`working`) | `2 h` (7200 s) |
| Amber after (`waiting`) | `24 h` (86400 s) |
| Most frequent heartbeat push | `45 min` (2700 s) |
| Notion parent page | [Solid Engine](https://app.notion.com/p/43588f488e2b8150bb56c49c8d6f0220) (`43588f48-8e2b-8150-bb56-c49c8d6f0220`) |
| Notion database ("Agents at work") | [Agents at work](https://app.notion.com/p/43588f488e2b81b78f24c1e232917a4f) (`43588f48-8e2b-81b7-8f24-c1e232917a4f`) |

## 1. The board

`agent-board` is an orphan branch that never merges into `main`, so it never conflicts with code. It holds:

- `claims/<id>.json`, one file per active claim.
- `log.md`, one line per claim, takeover and release, newest first. Git history is the audit trail.
- `locks/merge.json` while someone holds the merge lock (see [section 7](#7-merge-lock)); no file means the lock is free.
- `.github/workflows/agent-board.yml` (preserved across plumbing commits so GitHub Actions triggers on `agent-board` pushes).

Claim file (the contract every part of the system shares):

```json
{
  "id": "2026-12-13-1843-claude-board-script",
  "agent": "Claude",
  "agentName": "thread or session name",
  "task": "Build the board script",
  "branch": "feat/board-script",
  "worktree": ".worktrees/feat-board-script",
  "areas": ["tools/agent_board", "tests/agent_board"],
  "state": "working",
  "startedAt": "2026-12-13T18:43:00Z",
  "heartbeatAt": "2026-12-13T19:40:00Z",
  "link": "URL of the thread, PR or issue",
  "takenOverFrom": null
}
```

- `areas` are path prefixes. Two claims overlap when one prefix starts with the other (segment-aware). Shared files (`STATUS.md`, `docs/ARCHITECTURE.md`, `docs/SETUP.md`, `README.md`) never count as overlap.
- `state`: `working`, `waiting` (waiting on the owner), `done`. Release deletes the file and adds a log line.

## 2. The command

`python -m tools.agent_board <command>`:

| Command | What it does |
|---|---|
| `claim --agent --task --areas [--branch --agent-name --worktree --link]` | Fetch `agent-board`, refuse if an active claim overlaps (name it), write the claim with git plumbing (`hash-object`, `mktree`, `commit-tree`: no checkout), push. A rejected push means a race: refetch, re-check, retry up to 3 times. This is the lock. |
| `beat [--state working\|waiting] [--id] [--force]` | Refresh `heartbeatAt` for the current branch's claim. |
| `release [--id] [--branch] [--reason]` | Remove the claim, log it. |
| `takeover --id --reason --agent [...]` | Only for an amber claim, and refused if its branch had a commit within `2 h`. Writes a new claim with `takenOverFrom` and logs who and why. Continue on the same branch where possible. |
| `list [--offline]` | Show the board (green, amber, done) plus sweep findings. Works offline from the last fetch. |
| `sweep [--dry-run] [--offline]` | Release claims whose branch is merged into `main`; list "unclaimed work": branches with commits in the last 24 h, not merged, with no claim. |
| `install-hooks` | Run `git config core.hooksPath .githooks`. |

Offline: `claim` stops with a clear message (never pretends to hold a lock); `beat` and `release` queue in `.git/agent-board-pending.json` and send on the next successful call.

## 3. Heartbeat, amber, takeover

- Every commit on a claimed branch refreshes the heartbeat (`post-commit` hook), pushing at most every `45 min`.
- Long work without commits: run `beat` about hourly.
- Amber: `working` claim with no heartbeat for `2 h`; `waiting` claim after `24 h`.
- Takeover is allowed at amber, unless the branch has a recent commit (alive but forgot to beat).

## 4. When an agent ignores the rule or crashes

1. **Rule** in `AGENTS.md`.
2. **pre-commit hook** in `.githooks/pre-commit` blocks commits on any branch except `main` / `agent-board` that has no active claim, and prints the exact claim command. `python -m tools.agent_board install-hooks` turns hooks on.
3. **post-merge hook** in `.githooks/post-merge` runs `sweep`, so merged work releases itself.
4. **Backstop**: `sweep` shows unclaimed branches on the board and in Notion, which catches `--no-verify`.
5. **Crash**: heartbeat stops, claim turns amber, another agent may take over.

## 5. Notion mirror

- Workflow `.github/workflows/agent-board.yml`: `on: push` to `agent-board` with `paths: ['claims/**', 'log.md']`, concurrency group `agent-board-notion-sync` with `cancel-in-progress: true`, no dependency install, runs `python -m tools.agent_board.notion_sync` using stdlib `urllib.request`.
- Writes to the **Agents at work** database (`43588f48-8e2b-81b7-8f24-c1e232917a4f`) under [Solid Engine](https://app.notion.com/p/43588f488e2b8150bb56c49c8d6f0220): `Task`, `Claim ID`, `Agent`, `Branch`, `Areas`, `State`, `Status` (formula), `Started`, `Heartbeat`, `Link`, `Taken over from`, plus rows for unclaimed work. Released claims become `done`, never deleted. Repo to Notion only, never back.
- A Notion formula column (`Status`) computes `Green` / `Amber` / `Done` / `Unclaimed` from `Heartbeat` and `State`, so Notion stays truthful between syncs or if the workflow stops.
- Token: GitHub Actions secret `NOTION_TOKEN`. Missing secret: the job exits cleanly with a notice.

## 6. Owner setup (about 5 minutes)

1. Push both branches to GitHub:
   ```sh
   git push origin main agent-board
   ```
2. Create a Notion internal integration at `https://www.notion.so/profile/integrations`.
3. Open the **Solid Engine** Notion page (`https://app.notion.com/p/43588f488e2b8150bb56c49c8d6f0220`), click `...` > **Connections**, and connect your new integration.
4. In GitHub (`ahsanabdullah90/solid-engine`), go to **Settings > Secrets and variables > Actions** and add a repository secret named `NOTION_TOKEN` with the integration's secret token.
5. In any other local clone of `solid-engine`, run:
   ```sh
   python -m tools.agent_board install-hooks
   ```

## 7. Merge lock

One merge into `main` at a time. The lock is `locks/merge.json` on `agent-board`, written with the same fetch, re-check and push-retry loop as `claim`, so two agents racing for it cannot both win. Claims, `log.md` and the workflow are left as they are.

```json
{
  "holder": "Claude",
  "agentName": "Worker 1",
  "pr": 12,
  "branch": "feat/board-script",
  "takenAt": "2026-12-16T09:00:00Z",
  "heartbeatAt": "2026-12-16T09:20:00Z",
  "takenOverFrom": null
}
```

`python -m tools.agent_board merge-lock <command>`:

| Command | What it does |
|---|---|
| `take --agent --pr [--branch --agent-name]` | Take the lock for your PR (branch defaults to the current one). Refused while anyone holds it, naming the holder, PR, branch and heartbeat age. |
| `beat [--branch \| --pr]` | Refresh `heartbeatAt`. Only the holder's branch or PR. Run it about hourly during a long full check. |
| `release [--branch \| --pr] [--reason]` | Free the lock. Only the holder's branch or PR. |
| `status [--offline]` | `free`, or who holds it and since when; `amber` after `2 h` with no heartbeat. `list` shows the same line at the top. |
| `takeover --agent --pr --reason [--branch --agent-name]` | Only when the lock is amber. Records `takenOverFrom`. |

- `take`, `release` and `takeover` each add a `log.md` line. `beat` does not.
- Online only. Offline, `take` stops and says you do not hold the lock; `release` stops with "merge lock still held, retry `merge-lock release`". Nothing is queued for later.
- The Notion mirror ignores `locks/`, so the lock has no Notion row.
