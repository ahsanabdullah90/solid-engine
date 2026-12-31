# API use

Which screen files use each API call. Run from the repo folder:

```powershell
.\backend\.venv\Scripts\python.exe -m tools.api_use
```

Linux and macOS: `backend/.venv/bin/python -m tools.api_use`.

It reads `backend/openapi.json` and the files in `frontend/src` (not the tests), changes nothing,
and prints three lists:

- each API call that screens use, with the files
- API calls that no screen uses
- calls written in the screen code that `openapi.json` does not have

It reads the code as text, so check a line before acting on it:

- `(?)` marks a guess: part of the address is filled in while the app runs.
- A call may be listed as missing when the app answers it but leaves it out of `openapi.json`.
- A call whose address does not start with `/api/` as written in one string is not seen.
