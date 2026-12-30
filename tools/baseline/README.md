# Baseline numbers

Run after a trial scan, while Solid Engine is running, from the repo folder:

```powershell
.\backend\.venv\Scripts\python.exe -m tools.baseline
```

Linux and macOS: `backend/.venv/bin/python -m tools.baseline`.

It reads the app's database, changes nothing, and writes `.local/baseline/<date>.md` and `.json`:
files and bytes by kind and type, how many were read in full or held back from cloud AI and why,
private ones found, errors by code, duplicates, time per file and per step (from the activity
log), search time over a few made-up questions, database and cache size, app version and
computer name.

It holds counts and types only: never a file name, folder, content or search word.
It stays on this computer (`.local/` is not committed).

To measure a later version against an earlier report:

```powershell
.\backend\.venv\Scripts\python.exe -m tools.baseline --compare .local\baseline\first.json .local\baseline\second.json
```
