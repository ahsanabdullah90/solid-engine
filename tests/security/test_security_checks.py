"""The vulnerability and licence checks, and the promise behind a known finding."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / ".github" / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


audit = _script("audit.py")
licences = _script("licences.py")

TODAY = date(2026, 12, 27)
FINDING = audit.Finding("pillow", ("CVE-1", "GHSA-a"), "a crash")


def _exception(expires: str, package: str = "pillow") -> dict:
    return {"id": "GHSA-a", "package": package, "reason": "not used", "expires": expires}


def test_a_new_finding_fails() -> None:
    assert audit.judge([FINDING], [], TODAY)[0]
    assert audit.judge([FINDING], [_exception("2027-01-01", "other")], TODAY)[0]


def test_a_known_finding_is_reported_and_fails_once_it_runs_out() -> None:
    failing, known = audit.judge([FINDING], [_exception("2026-12-28")], TODAY)
    assert not failing and "not used" in known[0]

    failing, known = audit.judge([FINDING], [_exception("2026-12-27")], TODAY)
    assert "ran out" in failing[0] and not known


def test_every_exception_says_why_and_until_when() -> None:
    for entry in json.loads(audit.EXCEPTIONS.read_text(encoding="utf-8")):
        assert entry["id"] and entry["package"] and entry["reason"]
        date.fromisoformat(entry["expires"])


def test_the_reports_of_both_tools_are_read() -> None:
    python = audit.python_findings(
        {"dependencies": [{"name": "x", "version": "1", "vulns": [{"id": "CVE-2"}]}]}
    )
    via = {"name": "p", "url": "https://github.com/advisories/GHSA-b", "title": "t"}
    npm = audit.npm_findings(
        {"vulnerabilities": {"p": {"via": [{**via, "severity": "high"}]}, "q": {"via": ["p"]}}}
    )
    assert [f.ids for f in python] == [("CVE-2",)] and [f.ids for f in npm] == [("GHSA-b",)]


def test_a_package_locked_twice_is_audited_twice() -> None:
    text = "# header\na==1 ; python_version < '3.12'\na==2 ; python_version >= '3.12'\nb==3\n"
    assert audit.locked_python_sets(text) == [["a==1", "b==3"], ["a==2"]]


def test_licences() -> None:
    for good in [
        "MIT",
        "Apache-2.0 OR GPL-3.0",
        "MPL-2.0 AND (Apache-2.0 OR MIT)",
        "Mozilla Public License 2.0 (MPL 2.0)",
        "BlueOak-1.0.0",
    ]:
        assert licences.allowed(good), good
    for bad in ["GPL-3.0", "AGPL-3.0-only", "MIT AND GPL-2.0", "SSPL-1.0", "unknown", "Custom"]:
        assert not licences.allowed(bad), bad


def test_licence_exceptions_hold_for_their_packages_only() -> None:
    assert licences.passes("psycopg", "LGPL-3.0-only")
    assert licences.passes("caniuse-lite", "CC-BY-4.0")
    assert not licences.passes("another", "LGPL-3.0-only")
    assert not licences.passes("another", "CC-BY-4.0")
    assert not licences.passes("psycopg", "GPL-3.0")


def test_what_the_scanner_skipped_is_named() -> None:
    report = {"dependencies": [{"name": "x", "skip_reason": "not on PyPI"}, {"name": "y"}]}
    assert audit.python_skipped(report) == ["x: not on PyPI"]
    assert audit.python_findings(report) == []


def test_the_app_does_not_use_imagemath() -> None:
    """The known Pillow finding (security-exceptions.json) holds only while this is true."""
    code = [
        p
        for folder in ("backend/app", "backend/scripts", "tools")
        for p in (REPO_ROOT / folder).rglob("*.py")
    ]
    assert code
    assert [p.name for p in code if "ImageMath" in p.read_text(encoding="utf-8")] == []


def test_every_npm_lock_file_is_checked() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "*package-lock.json"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    found = {Path(path).parent.as_posix() for path in tracked}
    assert found == set(licences.NPM_FOLDERS) == set(audit.NPM_FOLDERS)
