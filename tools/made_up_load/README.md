# Made-up load

Keeps a folder of made-up text files changing, for a long endurance run of the app, and checks
afterwards that nothing was lost or altered. From the repo folder:

```powershell
.\backend\.venv\Scripts\python.exe -m tools.made_up_load run --folder <folder> --ledger <file> --minutes 480 --seed 1
.\backend\.venv\Scripts\python.exe -m tools.made_up_load check --folder <folder> --ledger <file>
```

Linux and macOS: `backend/.venv/bin/python -m tools.made_up_load ...`.

`run` makes `--files` files (default 200), then adds, renames, moves, rewrites or removes one
every `--every` seconds (default 5). The ledger lists each change before and after it is made.
To go on after a stop, give the same folder, ledger, seed and number of files.

`check` lists missing, changed and unexpected files and ends with 0 (nothing wrong), 1 (something
wrong) or 2 (could not check). After a power cut, the unfinished change may be either way.

Safety: `run` needs an empty folder (or its own), outside the repository, and a ledger outside the
folder. It only touches files its ledger names and that are still unchanged. Names starting with
`.solid` belong to the app and are left out.
