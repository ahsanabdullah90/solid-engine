# Machine notes (template)

Copy this file to `.local/machine-notes.md` in the repo folder and fill it in. The `.local/` folder is git-ignored,
so these notes stay on this computer. Never copy them into `STATUS.md` or any other committed file.

```powershell
New-Item -ItemType Directory -Force .local | Out-Null
Copy-Item docs\templates\machine-notes.example.md .local\machine-notes.md
```

## This computer

- **Name / owner:**
- **Windows version:**
- **Processor and RAM:**
- **Graphics:** (NVIDIA GPU or not; without one, GPU features run on the processor)
- **Installed:** Python version, Node.js version, Docker yes/no, Ollama, restic, rclone
- **Database mode:** Docker or local (`backend/scripts/local_services.py`)

## Local settings

- Setup steps (API keys, backup folder, optional tools): run `python -m tools.machine_setup` instead of writing them here
- Last manual database backup (path under `.solid_cache/db_snapshots/`):

## Notes
