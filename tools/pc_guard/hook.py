"""A Claude Code PreToolUse hook that refuses commands which can damage a computer.

Only a short list of commands passes; everything else is refused. It reads the command, not
what a program does inside, so it is one barrier and not the only one. Exit code 2 refuses; 0 leaves the usual
permission prompt in charge. Standard library only.
"""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any

CLONE = Path(__file__).resolve().parents[2]
CONFIG = Path(".local") / "pc-guard.json"


class Refused(Exception):
    pass


# Programs that only read and print. Get-* and Select-* count as such too.
_READERS = frozenset(
    "dir ls type cat gc findstr grep head tail echo sed cd whoami hostname tasklist netstat "
    "where-object measure-object format-table format-list test-path".split()
)
# Readers that print what files hold.
_SHOWS_CONTENT = frozenset(
    "type cat gc get-content findstr grep head tail sed select-string".split()
)
_LISTS = frozenset("dir ls gci get-childitem".split())
_COPIES = frozenset("cp copy copy-item".split())
_COPY_FLAGS = frozenset("-destination -path -literalpath -force -f -n -v /y".split())
_WRITES = frozenset("set-content add-content out-file new-item mkdir md tee tee-object".split())
_WRITE_FLAGS = frozenset(
    "-path -literalpath -filepath -value -itemtype -force -append -encoding -nonewline -p -a".split()
)
_GIT = frozenset(
    "status log show diff fetch pull switch branch rev-parse ls-files blame add commit stash".split()
)
_BRANCH_LISTING = frozenset("-a -r -v -vv --all --list --show-current".split())
_NPM = (["ci"], ["test"], ["run", "typecheck"], ["run", "test"], ["run", "build"])
# The app's own scripts, by their place in the clone. Any other script is refused.
_APP_SCRIPTS = ("start.ps1", "stop.ps1", "start.sh", "SolidEngine.bat")
_PYTHON_SCRIPTS = (
    ".github/scripts/check_pr_rules.py",
    "backend/scripts/run_all_checks.py",
    "tools/pc_guard/guard.py",
)
_PIP_FLAGS = frozenset(
    "-r --requirement -c --constraint -e -q --quiet -U --upgrade --require-hashes --no-deps".split()
)
_NOWHERE = frozenset({"nul", "/dev/null", "$null"})


def split_commands(text: str) -> list[list[str]]:
    """The simple commands of a line, each as its words; redirect targets follow a ">" word.

    Quotes are understood. Anything that builds a command from parts is refused.
    """
    commands: list[list[str]] = [[]]
    word, quote, started = "", "", False

    def end_word() -> None:
        nonlocal word, started
        if started:
            commands[-1].append(word)
        word, started = "", False

    i = 0
    while i < len(text):
        char = text[i]
        if quote:
            if char == quote:
                quote = ""
            elif quote == '"' and (char == "`" or text.startswith("$(", i)):
                raise Refused("a command built from another command")
            else:
                word += char
        elif char in "'\"":
            quote, started = char, True
        elif char in "`^(){}" or text.startswith(("$(", "<<", "@'", '@"'), i):
            raise Refused(f"it cannot be read for certain ({char})")
        elif char in " \t":
            end_word()
        elif char in ";|\n\r" or (char == "&" and not text.startswith("&>", i)):
            if char == "&" and i and text[i - 1] == ">":  # 2>&1
                word, started = word + char, True
            else:
                end_word()
                commands.append([])
        elif char == ">":
            if word in ("1", "2", "3", "*", "&"):
                word, started = "", False
            end_word()
            if text.startswith("&", i + 1):  # 2>&1 joins streams and writes no file
                i += 2
                while i < len(text) and text[i].isdigit():
                    i += 1
                continue
            if not (commands[-1] and commands[-1][-1] == ">"):
                commands[-1].append(">")
        else:
            word, started = word + char, True
        i += 1
    if quote:
        raise Refused("a quote is not closed")
    end_word()
    return [words for words in commands if words]


def _absolute(path: str, cwd: str) -> str:
    path = path.replace("\\", "/")
    if not (path.startswith("/") or re.match(r"[A-Za-z]:", path)):
        path = posixpath.join(cwd.replace("\\", "/"), path)
    elif re.match(r"[A-Za-z]:(?!/)", path):
        raise Refused("a path relative to another drive")
    real = posixpath.normpath(path)
    if os.path.exists(real):
        real = os.path.realpath(real).replace("\\", "/")
    return real.lower() if re.match(r"[A-Za-z]:", real) else real


def _inside(path: str, folder: str, cwd: str) -> bool:
    place, root = _absolute(path, cwd), _absolute(folder, cwd)
    return place == root or place.startswith(root.rstrip("/") + "/")


def _is_secret(word: str) -> bool:
    """A word that names the file with the keys (.env), also by a pattern that would match it."""
    if word.lower().startswith("env:"):  # the settings of the session hold keys too
        return True
    for part in re.split(r"[=,]|(?<=-[A-Za-z])[:]|(?<=[A-Za-z]{2}):", word):
        base = part.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
        if base == ".env.example" or not base:
            continue
        if base == ".env" or base.startswith(".env."):
            return True
        if re.search(r"[*?\[]", base) and any(
            fnmatch.fnmatch(name, base) for name in (".env", ".env.local")
        ):
            return True
    return False


def check_write(path: str, cwd: str, config: dict[str, Any], clone: str) -> None:
    if path.lower() in _NOWHERE:
        return
    if not path or re.search(r"[$%~*?\[\]]", path):
        raise Refused(f"where it writes cannot be told: {path or 'nothing named'}")
    if _is_secret(path):
        raise Refused("the file with the keys")
    roots = [clone, *([config["evidence"]] if config.get("evidence") else [])]
    if not any(_inside(path, root, cwd) for root in roots):
        raise Refused(f"it writes outside the app's folder and the evidence folder: {path}")
    guarded = ("tools/pc_guard", CONFIG.as_posix(), ".claude")
    if any(_inside(path, posixpath.join(clone.replace("\\", "/"), part), cwd) for part in guarded):
        raise Refused("it changes the guard or its settings")


def _name(program: str) -> str:
    name = program.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(exe|cmd)$", "", name)


def _own_tool(program: str, cwd: str, clone: str) -> bool:
    """A program of the clone's own venv."""
    if "/" not in program.replace("\\", "/"):
        return False
    venvs = (f"{clone}/backend/.venv", f"{clone}/.venv")
    return any(_inside(program, venv.replace("\\", "/"), cwd) for venv in venvs)


def _is_app_file(path: str, names: tuple[str, ...], cwd: str, clone: str) -> bool:
    root = clone.replace("\\", "/")
    place = _absolute(path, cwd).lower()
    return any(place == _absolute(f"{root}/{name}", cwd).lower() for name in names)


def _values(args: list[str]) -> list[str]:
    """The arguments, with "-X:value" and "--x=value" taken apart."""
    found: list[str] = []
    for arg in args:
        joined = re.fullmatch(r"(--?[A-Za-z][\w-]*)[:=](.*)", arg)
        found += [joined[1], joined[2]] if joined else [arg]
    return found


def _no_path_outside(args: list[str], cwd: str, config: dict[str, Any], clone: str) -> None:
    """For a program that can write: no argument may name a place outside."""
    roots = [clone, *([config["evidence"]] if config.get("evidence") else [])]
    for value in _values(args):
        if value.lower() in _NOWHERE:
            continue
        absolute = re.match(r"[A-Za-z]:|[\\/]|~", value)
        climbs = re.search(r"(^|[\\/])\.\.([\\/]|$)", value)
        glued = re.match(r"-[A-Za-z]([A-Za-z]:[\\/].*|[\\/].*)", value)  # -oC:/somewhere
        if "://" in value:
            raise Refused("an address on the network")
        if glued:
            raise Refused(f"an option that names a path: {value}")
        if (absolute or climbs) and not any(_inside(value, root, cwd) for root in roots):
            raise Refused(f"a path outside the app's folder: {value}")


def _check_git(args: list[str], cwd: str, config: dict[str, Any], clone: str) -> None:
    folder = cwd
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            folder, args = _absolute(args[1], cwd), args[2:]
        elif args[0] in ("--no-pager", "--no-optional-locks", "--version"):
            args = args[1:]
        else:
            raise Refused(f"git option {args[0]}")
    if not _inside(folder, clone, cwd):
        raise Refused("git on a folder outside the app's")
    if not args:
        return
    sub, rest = args[0], args[1:]
    if sub not in _GIT:
        raise Refused(f"git {sub} is not on the list")
    short = "".join(a[1:] for a in rest if re.fullmatch(r"-[a-zA-Z]+", a))
    long = {a.split("=")[0] for a in rest if a.startswith("--")}
    if long & {"--output", "--output-directory", "--ext-diff", "--upload-pack", "--exec"}:
        raise Refused("a git option that writes a file or runs a program")
    if sub == "stash" and rest[:1] != ["list"]:
        raise Refused("only git stash list")
    if sub == "branch" and any(a not in _BRANCH_LISTING for a in rest):
        raise Refused("git branch may only list")
    if sub == "switch" and (
        set(short) & {"f", "C"}
        or long & {"--force", "--discard-changes", "--force-create", "--merge", "--orphan"}
    ):
        raise Refused("git switch that can throw work away")
    if sub in ("fetch", "pull"):
        if sub == "pull" and "--ff-only" not in rest:
            raise Refused("git pull without --ff-only")
        if (
            "f" in short
            or long & {"--force", "--rebase"}
            or any(a.startswith("+") or ":" in a or "@" in a for a in rest)
        ):
            raise Refused(f"git {sub} that can overwrite or reach elsewhere")
    if sub == "commit" and long & {"--amend"}:
        raise Refused("git commit --amend rewrites history")
    if sub == "commit" and (long & {"--no-verify"} or "n" in short):
        raise Refused("git commit --no-verify skips the checks")
    _no_path_outside(rest, folder, config, clone)


def _check_pip(args: list[str], cwd: str, config: dict[str, Any], clone: str) -> None:
    words = _values(args)
    if words[:1] in (["list"], ["show"], ["freeze"], ["--version"], ["check"]):
        _no_path_outside(words[1:], cwd, config, clone)
        return
    if words[:1] != ["install"]:
        raise Refused("pip may only install and list")
    if any(a.startswith("-") and a not in _PIP_FLAGS for a in words[1:]):
        raise Refused("a pip option that is not on the list")
    _no_path_outside(words[1:], cwd, config, clone)


def _check_ruff(args: list[str], cwd: str, config: dict[str, Any], clone: str) -> None:
    lowered = [a.split("=")[0].lower() for a in args]
    if lowered[:1] == ["format"]:
        if not {"--check", "--diff"} & set(lowered):
            raise Refused("a formatter rewrites files")
    elif lowered[:1] not in (["check"], ["rule"], ["--version"]):
        raise Refused("ruff may only check")
    if {
        "--fix",
        "--unsafe-fixes",
        "--fix-only",
        "--add-noqa",
        "--output-file",
        "-o",
        "--config",
    } & set(lowered):
        raise Refused("a ruff option that writes")
    _no_path_outside(args, cwd, config, clone)


def _check_python(
    program: str, args: list[str], cwd: str, config: dict[str, Any], clone: str
) -> None:
    if not _own_tool(program, cwd, clone):
        raise Refused("only the clone's own Python")
    rest = list(args)
    while rest and re.fullmatch(r"-[IBEsSuOq]+", rest[0]):
        rest = rest[1:]
    if rest in (["--version"], ["-V"]):
        return
    if rest[:1] == ["-m"] and len(rest) > 1:
        module, module_args = rest[1], rest[2:]
        if module == "pip":
            _check_pip(module_args, cwd, config, clone)
        elif module == "ruff":
            _check_ruff(module_args, cwd, config, clone)
        elif module in ("pytest", "mypy"):
            # --basetemp empties the folder it names; the others load settings or code.
            if any(
                re.match(r"--basetemp|--rootdir|--confcutdir|--override-ini|-o|-p|-c", a)
                for a in module_args
            ):
                raise Refused(f"a {module} option that is not on the list")
            _no_path_outside(module_args, cwd, config, clone)
        else:
            raise Refused(f"python -m {module} is not on the list")
        return
    if (
        not rest
        or rest[0].startswith("-")
        or not _is_app_file(rest[0], _PYTHON_SCRIPTS, cwd, clone)
    ):
        raise Refused("a script or code that is not one of the app's own")
    if not rest[0].replace("\\", "/").endswith("tools/pc_guard/guard.py"):
        _no_path_outside(rest[1:], cwd, config, clone)


def _check_shell(name: str, args: list[str], cwd: str, clone: str) -> None:
    """A shell may only run one of the app's own scripts."""
    rest = list(args)
    if name in ("powershell", "pwsh"):
        while rest and rest[0].lower() in ("-noprofile", "-noninteractive", "-nologo"):
            rest = rest[1:]
        if len(rest) > 1 and rest[0].lower() == "-executionpolicy":
            rest = rest[2:]
        if rest[:1] == [] or rest[0].lower() != "-file":
            raise Refused(f"{name} with a command in its arguments")
        rest = rest[1:]
    if not rest or name == "cmd" or not _is_app_file(rest[0], _APP_SCRIPTS, cwd, clone):
        raise Refused(f"{name} may only run the app's own scripts")


def _check_reader(name: str, args: list[str], piped_listing: list[str] | None) -> None:
    lowered = [a.lower() for a in args]
    if name == "hostname" and args:
        raise Refused("hostname with a name sets it")
    if name == "sed":
        if (
            lowered[:1] != ["-n"]
            or len(args) < 2
            or not re.fullmatch(r"(\d+|\$)(,(\d+|\$))?p", args[1])
        ):
            raise Refused("sed may only print lines")
        if any(a.startswith("-") for a in args[2:]):
            raise Refused("a sed option that is not on the list")
    if name not in _SHOWS_CONTENT:
        return
    typed = [a for a in args if re.search(r"\*\.[A-Za-z0-9]+$", a)]  # a file type, such as *.py
    recursive = (
        name == "grep"
        and any(
            re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*|--recursive|--dereference-recursive", a)
            for a in args
        )
    ) or (name == "findstr" and "/s" in lowered)
    if recursive and not (typed or any(a.startswith("--include=") for a in lowered)):
        raise Refused("a search through every file would reach the file with the keys")
    if piped_listing is not None and not any(
        re.search(r"\*\.[A-Za-z0-9]+$", a) for a in piped_listing
    ):
        raise Refused("reading every listed file would reach the file with the keys")


def check_command(
    words: list[str], cwd: str, config: dict[str, Any], clone: str, piped: list[str] | None = None
) -> None:
    targets = [words[i + 1] if i + 1 < len(words) else "" for i, w in enumerate(words) if w == ">"]
    for target in targets:
        check_write(target, cwd, config, clone)
    if ">" in words:
        words = words[: words.index(">")]
    if words[:1] == ["&"]:
        words = words[1:]
    if not words:
        return
    program, args = words[0], words[1:]
    name = _name(program)
    if any(_is_secret(word) for word in words[1:]):
        raise Refused("it names the file with the keys")
    if re.search(r"[$%]", program):
        raise Refused("which program it runs cannot be told")
    with_path = "/" in program.replace("\\", "/")
    python = re.fullmatch(r"python[\d.]*", name) is not None
    if python:
        _app_folder(cwd, clone)
        _check_python(program, args, cwd, config, clone)
    elif name in ("pip", "pip3", "ruff"):
        if not _own_tool(program, cwd, clone):
            raise Refused(f"only the clone's own {name}")
        _app_folder(cwd, clone)
        (_check_ruff if name == "ruff" else _check_pip)(args, cwd, config, clone)
    elif with_path:
        if not _is_app_file(program, _APP_SCRIPTS, cwd, clone) or args:
            raise Refused("a program that is not on the list")
    elif name in ("powershell", "pwsh", "bash", "sh"):
        _app_folder(cwd, clone)
        _check_shell(name, args, cwd, clone)
    elif name in ("get-clipboard", "get-credential"):
        raise Refused(f"{name} reads passwords")
    elif name in _READERS or name.startswith(("get-", "select-")) or name in ("gci", "sls"):
        if any(re.search(r"\$(?!null\b)", a) for a in args) and name in _SHOWS_CONTENT:
            raise Refused("which file it reads is only known when it runs")
        _check_reader("select-string" if name == "sls" else name, args, piped)
    else:
        if any(re.search(r"\$|%\w+%", a) for a in args):
            raise Refused("an argument that is only known when it runs")
        if name == "git":
            _check_git(args, cwd, config, clone)
        elif name == "npm":
            plain = [a for a in args if a not in ("-s", "--silent")]
            if plain not in _NPM:
                raise Refused("npm may only ci, test, and run typecheck, test or build")
            _app_folder(cwd, clone)
        elif name in _COPIES or name in _WRITES:
            _check_copy_or_write(name, _values(args), cwd, config, clone)
        else:
            raise Refused(f"{name} is not on the list")


def _app_folder(cwd: str, clone: str) -> None:
    if not _inside(cwd, clone, cwd):
        raise Refused("it runs outside the app's folder")


def _check_copy_or_write(
    name: str, args: list[str], cwd: str, config: dict[str, Any], clone: str
) -> None:
    flags = _COPY_FLAGS if name in _COPIES else _WRITE_FLAGS
    if any(a.startswith("-") and a.lower() not in flags for a in args):
        raise Refused(f"a {name} option that is not on the list")
    lowered = [a.lower() for a in args]
    if "-itemtype" in lowered:
        kind = lowered[lowered.index("-itemtype") + 1 : lowered.index("-itemtype") + 2]
        if kind not in (["file"], ["directory"]):
            raise Refused("links are not made")
    valued = ("-value", "-itemtype", "-encoding")
    named = [
        args[i + 1]
        for i, a in enumerate(lowered[:-1])
        if a in (("-destination",) if name in _COPIES else ("-path", "-literalpath", "-filepath"))
    ]
    plain = [
        a
        for i, a in enumerate(args)
        if not a.startswith("-") and a.lower() != "/y" and not (i and lowered[i - 1] in valued)
    ]
    if name in _COPIES:
        if not named and len(plain) < 2:
            raise Refused("where it copies to cannot be told")
        check_write(named[0] if named else plain[-1], cwd, config, clone)
        return
    targets = named or (plain[:1] if name in ("set-content", "add-content") else plain)
    for target in targets or [""]:
        check_write(target, cwd, config, clone)


def load_config(clone: Path) -> dict[str, Any]:
    path = clone / CONFIG
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict) or not isinstance(config.get("allow", []), list):
        raise Refused("the guard's list cannot be read")
    return config


def decide(event: dict[str, Any], config: dict[str, Any], clone: str) -> None:
    """Raise Refused for a tool call that may not go ahead."""
    tool, given = event["tool_name"], event["tool_input"]
    cwd = event.get("cwd") or clone
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        check_write(given.get("file_path") or given.get("notebook_path") or "", cwd, config, clone)
    elif tool in ("Read", "Grep", "Glob"):
        if any(
            _is_secret(str(given.get(key) or ""))
            for key in ("file_path", "path", "glob", "pattern" if tool == "Glob" else "glob")
        ):
            raise Refused("the file with the keys")
    elif "command" in given or tool in ("Bash", "PowerShell"):
        text = given["command"]
        if text.strip() in config.get("allow", []):
            return
        folder, listing = cwd, None
        for words in split_commands(text):
            name = _name(words[0])
            if name in ("cd", "set-location", "sl", "chdir"):
                target = [w for w in words[1:] if w.lower() not in ("/d", "-path", "-literalpath")]
                if len(target) != 1 or re.search(r"[$%~*?]|^-", target[0]):
                    raise Refused("which folder it goes to cannot be told")
                folder = _absolute(target[0], folder)
                continue
            check_command(words, folder, config, clone, listing)
            # What a listing hands on to the next command in the same pipe.
            listing = (
                words[1:]
                if name in _LISTS
                or (listing is not None and name.startswith(("where", "select-obj")))
                else None
            )


def main() -> int:
    try:
        event = json.load(sys.stdin.buffer)
        decide(event, load_config(CLONE), str(CLONE))
    except Refused as exc:
        print(f"Refused by pc_guard: {exc}. Ask before trying another way.", file=sys.stderr)
        return 2
    except BaseException as exc:  # what cannot be decided is refused
        print(f"Refused by pc_guard: it could not decide ({type(exc).__name__}).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
