# Solid Engine v2 — Zero-Loss Local Data Guardian

Zero-loss local data guardian, deduplicator, hybrid semantic search engine, and Project/Personal knowledge linker built with **FastAPI**, **PostgreSQL 16 + pgvector**, **Redis + ARQ**, **LangGraph**, **hardware-adaptive local AI (CPU or optional NVIDIA GPU)**, **DeepSeek**, **Claude**, and **React + Vite + Tailwind CSS**.

## Where things are

| Read this | For |
| --- | --- |
| [STATUS.md](STATUS.md) | Live snapshot: Now, latest check results, and owner decisions. |
| [AGENTS.md](AGENTS.md) | How we work, for people and AI agents: syncing with GitHub, branches, sign-off, checks, safety rules. (`CLAUDE.md` just loads it for Claude Code.) |
| [docs/SETUP.md](docs/SETUP.md) | Installing and running the app on Windows, Linux or macOS; requirements, AI models, optional tools. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How the app works: pipeline, database, REST API, settings, error handling. |
| [docs/ENGINEERING.md](docs/ENGINEERING.md) | Coding standards for the backend, frontend and tests. |
| [docs/adr/](docs/adr/) | Decision records: why each major part of the stack was chosen. |
| [docs/plans/](docs/plans/) | Lean pipeline (`Updates-Planned.md`) and completed log (`Updates-Completed.md`), one line per update. |

## Windows Quick Start

Works on any Windows 10/11 PC or laptop; no NVIDIA graphics card or Docker needed.

1. Install [Git](https://git-scm.com/download/win), [Python 3.12 or 3.11](https://www.python.org/downloads/windows/) (tick **Add python.exe to PATH**) and [Node.js 24 LTS](https://nodejs.org/) (22.12 or newer also runs the app).
2. In PowerShell, in any folder you like:
   ```powershell
   git clone https://github.com/ahsanabdullah90/solid-engine.git
   cd solid-engine
   .\SolidEngine.bat
   ```
3. The first run sets everything up and creates `.env` from `.env.example`. Add your API keys in the app or in `.env` when ready (they stay on this computer). `python -m tools.machine_setup` shows which setup steps this computer still needs ([details](docs/SETUP.md#setup-on-each-computer)).

Linux/macOS: `./start.sh` (no Docker needed). Manual setup, GPU extras and requirements: [docs/SETUP.md](docs/SETUP.md).
