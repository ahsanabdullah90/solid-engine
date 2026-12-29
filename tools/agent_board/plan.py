"""The plan's phases and numbered steps: the only things the Notion mirror shows.

Names live here; which steps are started or finished is in the STATUS.md table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PHASES: dict[int, tuple[str, dict[str, str]]] = {
    1: (
        "Prove the core on real files",
        {
            "1A": "Update both PCs",
            "1B": "Trial on copies, private mode",
            "1C": "Trial with cloud AI",
            "1D": "Baseline numbers",
            "1E": "Fix what the trial finds",
            "1F": "Setup safety",
            "1G": "Housekeeping",
        },
    ),
    2: (
        "Rules of the road",
        {
            "2A": "Decision records",
            "2B": "Engineering standards",
            "2C": "Architecture picture and threat model",
            "2D": "Repeatable installs",
            "2E": "Quality gates",
            "2F": "Security gates",
            "2G": "Definition of done",
        },
    ),
    3: (
        "Modular skeleton",
        {
            "3A": "Module map and boundary check",
            "3B": "Adapters",
            "3C": "Module registry",
            "3D": "Move modules, smallest first",
            "3E": "API contract",
            "3F": "Screens on the contract",
            "3G": "Library upgrades",
            "3H": "End-to-end tests",
        },
    ),
    4: (
        "Install, run and update like a normal Windows app",
        {
            "4A": "Database packaging test build",
            "4B": "Queue and Redis test build",
            "4C": "One supervisor",
            "4D": "Screens served by the app",
            "4E": "Installer",
            "4F": "Safe updates",
            "4G": "Version numbers and releases",
            "4H": "Clean-PC test",
        },
    ),
    5: (
        "Stronger privacy gate and security",
        {
            "5A": "Privacy test set",
            "5B": "Layered detection",
            "5C": "Whole-file check",
            "5D": "One cloud door",
            "5E": "“What left this PC” log",
            "5F": "Security checklist",
            "5G": "Second audit of safety rules",
        },
    ),
    6: (
        "Read more kinds of files, better",
        {
            "6A": "Reader plug-ins",
            "6B": "True file type",
            "6C": "Office files",
            "6D": "Email",
            "6E": "Scans",
            "6F": "Photos and archives",
            "6G": "Languages",
            "6H": "Reading test set",
        },
    ),
    7: (
        "Search and chat you can trust",
        {
            "7A": "Question set",
            "7B": "Better word search",
            "7C": "Filters",
            "7D": "Search screen",
            "7E": "Checked answers",
            "7F": "Conversations",
            "7G": "Optional local re-ranker",
            "7H": "Measurement in the checks",
        },
    ),
    8: (
        "Smarter organising with measured accuracy",
        {
            "8A": "Accuracy harness",
            "8B": "Thresholds from data",
            "8C": "Rule suggestions",
            "8D": "Names and folders",
            "8E": "Tidy-up preview",
            "8F": "Intake folder",
            "8G": "Rules as files",
            "8H": "One undo page",
        },
    ),
    9: (
        "Backups, recovery and two PCs",
        {
            "9A": "Backup health",
            "9B": "Restore drills",
            "9C": "Rebuild guide",
            "9D": "Settings bundle",
            "9E": "Map of where files live",
            "9F": "Private files to the cloud",
            "9G": "Alerts",
        },
    ),
    10: (
        "Version 1.0 and long-term upkeep",
        {
            "10A": "Logs and a diagnostics bundle",
            "10B": "Speed and size limits",
            "10C": "Upgrade routine",
            "10D": "Release routine",
            "10E": "User guide and in-app help",
            "10F": "Accessibility pass",
            "10G": "Second full audit",
            "10H": "Thirty-day soak",
        },
    ),
}

SECTION = "## Plan progress"


@dataclass(frozen=True)
class Row:
    """One phase or step as it is shown."""

    key: str
    title: str
    phase: int
    state: str
    date: str | None


def parse_plan(status_text: str) -> list[Row]:
    """Read the STATUS.md table into one row per phase and per step.

    Raises ValueError for a missing table, a missing phase, or a step code that
    is unknown, listed twice or listed under the wrong phase.
    """
    _, found, rest = status_text.partition(f"\n{SECTION}\n")
    if not found:
        raise ValueError(f"STATUS.md has no '{SECTION}' section")
    table: dict[int, tuple[list[str], list[str], str]] = {}
    for line in rest.split("\n## ")[0].splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 4 or not cells[0].isdigit():
            continue
        phase = int(cells[0])
        if phase not in PHASES or phase in table:
            raise ValueError(f"unknown or repeated phase {phase}")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[3]):
            raise ValueError(f"phase {phase}: the date must be YYYY-MM-DD")
        table[phase] = (cells[1].split(), cells[2].split(), cells[3])
    if sorted(table) != sorted(PHASES):
        raise ValueError("the table needs one line for every phase")

    rows: list[Row] = []
    for phase, (name, steps) in PHASES.items():
        done, started, date = table[phase]
        listed = done + started
        if len(listed) != len(set(listed)) or not set(listed) <= set(steps):
            raise ValueError(f"phase {phase}: a step is unknown or listed twice")
        states = {
            code: "done" if code in done else "in progress" if code in started else "not started"
            for code in steps
        }
        if all(state == "done" for state in states.values()):
            phase_state = "done"
        else:
            phase_state = "in progress" if listed else "not started"
        rows.append(
            Row(
                f"plan:phase-{phase}",
                f"Phase {phase}: {name}",
                phase,
                phase_state,
                date if listed else None,
            )
        )
        rows.extend(
            Row(
                f"plan:{code}",
                f"{code} {title}",
                phase,
                states[code],
                date if code in listed else None,
            )
            for code, title in steps.items()
        )
    return rows
