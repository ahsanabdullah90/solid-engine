# CLAUDE.md

Instructions for Claude Code (and any other AI agent) working in this repository.
Everything here is self-contained: do not rely on a `CLAUDE.md` outside the repo or on files that exist on one computer only.

## Read first

1. [`STATUS.md`](STATUS.md): where the project stands (Now, Built, Planned). It is the source of truth.
2. [`AGENTS.md`](AGENTS.md): work boundaries (section 0), safety rules and engineering standards.
3. [`CONTRIBUTING.md`](CONTRIBUTING.md): setup on Windows, branches, sign-off, checks and the pull request checklist.

## Hard rules

- Work on a branch and open a pull request to `main`. Never push to `main`, and never merge your own pull request unless the owner tells you to.
- Update `STATUS.md` in every pull request. CI checks this.
- End every commit message with a sign-off naming you, for example:

  ```
  Signed-off-by: Claude Opus 5.5 (agent) <noreply@anthropic.com>
  Requested-by: <the person who asked for the change>
  ```

  CI fails a pull request with an unsigned commit.
- Commit nothing tied to one computer: no absolute paths, usernames, hardware notes, keys, `.env`, local databases, logs or editor settings. Put machine settings in `.env` and machine notes in `.local/` (both git-ignored).
- The app targets Windows PCs and laptops first. Commands in docs must work in Windows PowerShell; give the Linux/macOS form too when it differs.
- Keep the safety invariants in `AGENTS.md` section 2 (no hard deletes, hash-verified moves, owner approves moves, private files never go to the cloud, nothing downloaded without the owner's OK).
- Ask the owner before new features, new dependencies, paid APIs, downloads or changes to live data.

## Checks

Run the checks in [`CONTRIBUTING.md`](CONTRIBUTING.md#checks) before opening a pull request, or ask the `tester` agent (`.claude/agents/tester.md`). Report only results you actually ran.
