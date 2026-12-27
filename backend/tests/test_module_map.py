"""The module map in ``importlinter.toml`` covers the whole backend and can only get stricter.

``lint-imports`` enforces the map itself (full CI, and AGENTS.md section 7).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
CONFIG = BACKEND / "importlinter.toml"
# Today's forbidden imports. Lower this when one is removed; it must never go up.
EXCEPTIONS = 11
# Package files that hold no code and belong to no group.
EMPTY_PACKAGES = {"app", "app.api", "app.modules", "app.services", "app.workers"}

config = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
contracts = {contract["id"]: contract for contract in config["contracts"]}
features = {
    key: contract["source_modules"]
    for key, contract in contracts.items()
    if key not in ("core", "adapters", "entry")
}


def app_modules() -> list[str]:
    names = []
    for path in (BACKEND / "app").rglob("*.py"):
        parts = list(path.relative_to(BACKEND).with_suffix("").parts)
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return sorted(names)


def covers(entry: str, module: str) -> bool:
    return module == entry or module.startswith(f"{entry}.")


def test_every_module_has_exactly_one_home() -> None:
    entry_points = [m for m in contracts["core"]["forbidden_modules"] if m not in all_features()]
    groups = {
        "core": contracts["core"]["source_modules"],
        "adapters": contracts["adapters"]["source_modules"],
        "entry points": entry_points,
        **features,
    }
    for module in app_modules():
        if module in EMPTY_PACKAGES:
            continue
        homes = [
            name for name, entries in groups.items() if any(covers(e, module) for e in entries)
        ]
        assert len(homes) == 1, (
            f"{module} is in {homes or 'no group'}: list it in importlinter.toml"
        )


def all_features() -> list[str]:
    return [module for modules in features.values() for module in modules]


def test_the_contracts_agree_with_each_other() -> None:
    entry_points = contracts["entry"]["forbidden_modules"]
    for key in ("core", "adapters"):
        assert sorted(contracts[key]["forbidden_modules"]) == sorted(all_features() + entry_points)
    assert sorted(contracts["entry"]["source_modules"]) == sorted(all_features())
    for key, modules in features.items():
        others = [m for m in all_features() if m not in modules]
        assert sorted(contracts[key]["forbidden_modules"]) == sorted(others), key


def test_the_exception_list_only_shrinks() -> None:
    listed = [line for c in contracts.values() for line in c["ignored_imports"]]
    assert len(listed) == EXCEPTIONS
    assert not [line for line in listed if "*" in line], "name each import exactly"
    # A weaker setting would let a stale entry, or a whole package, slip through.
    for contract in contracts.values():
        assert "unmatched_ignored_imports_alerting" not in contract
        assert contract.get("as_packages", True) is True


def test_an_exception_that_no_longer_matches_fails(tmp_path: Path) -> None:
    tool = shutil.which("lint-imports", path=str(Path(sys.executable).parent))
    if tool is None:
        pytest.skip('import-linter is not installed: pip install -e ".[dev]"')
    stale = CONFIG.read_text(encoding="utf-8").replace(
        "ignored_imports = []", 'ignored_imports = ["app.config -> app.main"]', 1
    )
    (tmp_path / "stale.toml").write_text(stale, encoding="utf-8")
    proc = subprocess.run(
        [tool, str(tmp_path / "stale.toml"), "--no-cache"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode != 0
    assert "app.config -> app.main" in proc.stdout + proc.stderr
