"""Fail when a program or library needs more than a plain x86-64 processor.

    python .github/scripts/cpu_check.py <folder>

Every ELF and Windows program under the folder is disassembled with objdump (OBJDUMP names
another one). AVX, AVX-512 and BMI instructions are refused, except in pgvector's library inside
the functions it picks at run time only when the processor has them.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

# VEX and EVEX mnemonics start with "v"; these few "v" instructions are older virtualisation ones.
NOT_AVX = {
    "verr", "verw", "vmcall", "vmclear", "vmfunc", "vmlaunch", "vmload", "vmmcall", "vmptrld",
    "vmptrst", "vmread", "vmresume", "vmrun", "vmsave", "vmwrite", "vmxoff", "vmxon",
}  # fmt: skip
BMI = {"andn", "bextr", "blsi", "blsmsk", "blsr", "bzhi", "mulx", "pdep", "pext", "rorx",
       "sarx", "shlx", "shrx"}  # fmt: skip
# The names pgvector gives its run-time picked versions (GCC adds ".cold" and the like).
DISPATCHED = re.compile(
    r"(Avx512Popcount|F16c|\.(avx|avx2|avx512f?|fma|f16c|popcnt|arch_\w+))(\.[a-z]+(\.\d+)?)*$"
)
SYMBOL = re.compile(r"^[0-9a-f]+ <(.+)>:$")
INSTRUCTION = re.compile(r"^\s*[0-9a-f]+:\t(?:(?:lock|rep|repz|repnz|data16|cs|ds)\s+)*(\S+)")


def is_program(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("rb") as handle:
        start = handle.read(4)
    return start == b"\x7fELF" or start[:2] == b"MZ"


def newer_than_x86_64(mnemonic: str) -> bool:
    if mnemonic.startswith("v"):
        return mnemonic not in NOT_AVX
    return mnemonic in BMI or (mnemonic[-1:] in "lq" and mnemonic[:-1] in BMI)


def check(path: Path) -> tuple[Counter, Counter]:
    """Newer instructions per function: (allowed, refused)."""
    tool = os.environ.get("OBJDUMP") or "objdump"
    listing = subprocess.run(
        [tool, "-d", "--no-show-raw-insn", str(path)], check=True, capture_output=True, text=True
    ).stdout
    allowed, refused, function = Counter(), Counter(), "?"
    pgvector = path.name.startswith("vector.")
    for line in listing.splitlines():
        symbol = SYMBOL.match(line)
        if symbol:
            function = symbol.group(1)
            continue
        found = INSTRUCTION.match(line)
        if found and newer_than_x86_64(found.group(1)):
            (allowed if pgvector and DISPATCHED.search(function) else refused)[function] += 1
    return allowed, refused


def main(argv: list[str]) -> int:
    programs = sorted(p for p in Path(argv[0]).rglob("*") if is_program(p))
    if not any(p.name.startswith("vector.") for p in programs):
        print("[cpu-check] no pgvector library was found: the wrong folder?")
        return 1
    failed = 0
    for path in programs:
        allowed, refused = check(path)
        if allowed:
            names = ", ".join(sorted(allowed))
            print(f"[cpu-check] {path.name}: run-time picked functions: {names}")
        if refused:
            failed += 1
            worst = ", ".join(f"{name} ({n})" for name, n in refused.most_common(8))
            print(f"[cpu-check] {path.name}: NEEDS A NEWER PROCESSOR in {worst}")
    print(f"[cpu-check] {len(programs)} programs and libraries checked, {failed} refused")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
