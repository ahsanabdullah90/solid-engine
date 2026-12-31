"""Configuration constants for the Solid Engine agent board."""

from __future__ import annotations

REPO: str = "ahsanabdullah90/solid-engine"
MAIN_BRANCH: str = "main"
BOARD_BRANCH: str = "agent-board"
REMOTE_NAME: str = "origin"

SHARED_FILES: frozenset[str] = frozenset(
    {
        "STATUS.md",
        "docs/ARCHITECTURE.md",
        "docs/SETUP.md",
        "README.md",
        # Lists every change adds its own lines to, and files that are generated again.
        "docs/plans/Updates-Completed.md",
        "docs/plans/Updates-Planned.md",
        "backend/app/module_registry.py",
        "backend/importlinter.toml",
        "backend/openapi.json",
        "frontend/src/api/schema.d.ts",
    }
)

ALLOWED_AGENTS: tuple[str, ...] = (
    "Claude",
    "Codex",
    "Cursor",
    "Antigravity",
    "Human",
    "Other",
)

AMBER_AFTER_SECONDS: int = 2 * 3600
WAITING_AMBER_AFTER_SECONDS: int = 24 * 3600

# The merge lock lapses sooner than a claim: its holder is in the middle of one merge.
MERGE_LOCK_MINUTES: int = 15
MERGE_LOCK_MAX_MINUTES: int = 90
BEAT_PUSH_EVERY_SECONDS: int = 45 * 60
UNCLAIMED_LOOKBACK_SECONDS: int = 24 * 3600
MAX_PUSH_RETRIES: int = 3

NOTION_PARENT_PAGE_ID: str = "43588f48-8e2b-8150-bb56-c49c8d6f0220"
DEFAULT_NOTION_DATABASE_ID: str = "43588f48-8e2b-81b7-8f24-c1e232917a4f"
