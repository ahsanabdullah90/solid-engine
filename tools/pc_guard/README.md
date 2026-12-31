# pc_guard

Two barriers for work on a person's own computer. Neither is used by the app or by CI.

## The picture: before and after

    python -I tools/pc_guard/guard.py before --out <evidence folder>/before.json --also <folder outside the user's folder>
    python -I tools/pc_guard/guard.py after --against <evidence folder>/before.json --expect <path or pattern> ...

It records the commit and changed files of this clone, the files of the venv's and the base
Python (size, time, SHA-256), and for each top folder of the user's folder the number of code
files and the newest change. It opens no file of the user's folder and writes only its report.
`after` lists every difference and exits with 1 if one was not announced with `--expect`. For a
changed folder it shows the number of code files and the newest change, before and after. It keeps
its own picture beside the one from before (`before.after.json`, then `-2`, and so on), on that
computer only.
Work on a computer is not finished without that result.

## The lock on commands

`hook.py` is a Claude Code `PreToolUse` hook. Only a short list passes: reading commands, some
git commands, this clone's own Python, pip and ruff, a few npm scripts, the app's own start and
stop scripts, and copying or writing inside this clone and one evidence folder. The file with the
keys (`.env`) is never read, copied or written. Everything else is refused; the lists are at the
top of `hook.py`.

**Reading outside the clone is not stopped**, only `.env` is: the lock protects against damage,
not against looking.

**Limit:** it reads the command, not what a script does inside. Read a script before running it,
and compare the pictures afterwards.

Turn it on for one computer in `.claude/settings.local.json` (never committed), with the full
path of a Python. `onFailure` needs Claude Code 2.1.295 or later: without it a hook that fails
to start lets the call through.

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "C:/path/to/python.exe",
            "args": ["-I", "${CLAUDE_PROJECT_DIR}/tools/pc_guard/hook.py"],
            "onFailure": "block"
          }
        ]
      }
    ]
  }
}
```

The evidence folder and the exact commands that are allowed anyway are in `.local/pc-guard.json`,
written by the owner of the computer:

```json
{ "evidence": "D:/evidence", "allow": ["git stash drop"] }
```
