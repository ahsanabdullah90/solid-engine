"""Look for known vulnerabilities in the locked Python and npm packages.

    python .github/scripts/audit.py       needs pip-audit (`pip install pip-audit`) and npm

A finding fails the run. One that has to wait is listed, with its reason and an end date, in
.github/security-exceptions.json: it is still printed, and fails again from that date on.
The GPU add-on (PyTorch and what comes with it) is not locked, so it is not covered.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EXCEPTIONS = REPO_ROOT / ".github" / "security-exceptions.json"
# Every folder with an npm lock file.
NPM_FOLDERS = ("frontend", "tools/api-types")


@dataclass(frozen=True)
class Finding:
    package: str
    ids: tuple[str, ...]  # the advisory's names (CVE, GHSA, PYSEC)
    detail: str


def locked_python_sets(constraints: str) -> list[list[str]]:
    """Every locked `name==version`, whatever computer it is for.

    A package locked at two versions (one per Python version) goes into two lists, because
    pip-audit takes each name once.
    """
    sets: list[dict[str, str]] = []
    for line in constraints.splitlines():
        requirement = line.split(";")[0].strip()
        if not requirement or requirement.startswith("#"):
            continue
        name = requirement.split("==")[0]
        for group in sets:
            if name not in group:
                group[name] = requirement
                break
        else:
            sets.append({name: requirement})
    return [sorted(group.values()) for group in sets]


def python_findings(report: dict) -> list[Finding]:
    return [
        Finding(
            dep["name"],
            (vuln["id"], *vuln.get("aliases", [])),
            f"{dep['name']} {dep.get('version', '?')}; fixed in {vuln.get('fix_versions') or 'no release yet'}",
        )
        for dep in report["dependencies"]
        for vuln in dep.get("vulns", [])
    ]


def python_skipped(report: dict) -> list[str]:
    """Packages pip-audit could not look up, with its reason."""
    return [
        f"{dep['name']}: {dep['skip_reason']}"
        for dep in report["dependencies"]
        if dep.get("skip_reason")
    ]


def npm_findings(report: dict) -> list[Finding]:
    """Advisories only: packages that are listed for depending on a vulnerable one add nothing."""
    found: dict[str, Finding] = {}
    for entry in report["vulnerabilities"].values():
        for via in entry["via"]:
            if isinstance(via, dict):
                advisory = via["url"].rstrip("/").rsplit("/", 1)[-1]
                found[advisory] = Finding(
                    via["name"], (advisory,), f"{via['severity']}: {via['title']}"
                )
    return list(found.values())


def judge(findings: Iterable[Finding], exceptions: list[dict], today: date) -> tuple[list, list]:
    """Split findings into (lines that fail the run, lines only reported)."""
    failing: list[str] = []
    known: list[str] = []
    for finding in findings:
        line = f"{finding.package} {finding.ids[0]}: {finding.detail}"
        entry = next(
            (
                e
                for e in exceptions
                if e["package"].lower() == finding.package.lower() and e["id"] in finding.ids
            ),
            None,
        )
        if entry is None:
            failing.append(line)
        elif date.fromisoformat(entry["expires"]) <= today:
            failing.append(f"{line} (exception ran out on {entry['expires']})")
        else:
            known.append(f"{line} (known until {entry['expires']}: {entry['reason']})")
    return failing, known


def _json_from(command: list[str], cwd: Path) -> dict:
    # Both tools exit with 1 when they find something, so the report decides, not the exit code.
    proc = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"{command[0]} gave no report:\n{proc.stderr[-2000:]}") from None


def main() -> int:
    findings: list[Finding] = []
    unchecked = ["the GPU add-on (PyTorch and what comes with it): not locked"]
    constraints = (REPO_ROOT / "backend" / "constraints.txt").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        for number, requirements in enumerate(locked_python_sets(constraints)):
            listing = Path(tmp) / f"locked-{number}.txt"
            listing.write_text("\n".join(requirements) + "\n", encoding="utf-8")
            report = _json_from(
                [
                    sys.executable,
                    "-m",
                    "pip_audit",
                    "--no-deps",
                    "--disable-pip",
                    "--format=json",
                    f"--requirement={listing}",
                ],
                Path(tmp),
            )
            findings += [f for f in python_findings(report) if f not in findings]
            unchecked += [f"Python {line}" for line in python_skipped(report)]

    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("npm was not found.")
    for folder in NPM_FOLDERS:
        report = _json_from([npm, "audit", "--json"], REPO_ROOT / folder)
        if "vulnerabilities" not in report:
            raise SystemExit(f"npm audit gave no report for {folder}: {json.dumps(report)[:2000]}")
        findings += [f for f in npm_findings(report) if f not in findings]

    exceptions = json.loads(EXCEPTIONS.read_text(encoding="utf-8"))
    failing, known = judge(findings, exceptions, date.today())
    for line in unchecked:
        print(f"NOT CHECKED  {line}")
    for line in known:
        print(f"KNOWN  {line}")
    for line in failing:
        print(f"FAIL   {line}")
    print(f"{len(failing)} to fix, {len(known)} known.")
    return 1 if failing else 0


if __name__ == "__main__":
    raise SystemExit(main())
