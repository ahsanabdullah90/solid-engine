"""What a failed outside tool shows never carries a sign-in."""

import subprocess
import sys

import pytest

from app.services import tool_output
from app.services.tool_output import hide_logins

# Made at run time: nothing here looks like a real key in the source.
WORD = "".join(["made", "-", "up", "-", "word"])
USER = "someone"


@pytest.mark.parametrize(
    "address",
    [
        f"https://{USER}:{WORD}@example.invalid/repo",
        f"rest:http://{USER}:{WORD}@192.0.2.1:8000/",
        f"https://{WORD}@example.invalid",
        f"sftp://{USER}:p@ss@{WORD}@example.invalid/x",
        f"ftp://{USER}%40mail:{WORD}@example.invalid",
    ],
)
def test_a_sign_in_in_an_address_is_hidden(address: str) -> None:
    shown = hide_logins(f"Fatal: unable to open {address}: refused")

    assert WORD not in shown and "***@" in shown


def test_every_address_in_a_long_output_is_cleaned() -> None:
    line = f"retry https://{USER}:{WORD}@example.invalid/a failed\n"

    shown = hide_logins("x" * 100_000 + "\n" + line * 500)

    assert WORD not in shown and shown.count("***@") == 500 and len(shown) > 100_000


@pytest.mark.parametrize(
    "text",
    [
        "write to someone@example.invalid",
        "https://example.invalid/path/@latest",
        "no such file: C:\\Users\\x@y\\file",
        "user:word@host without an address start",
        "",
    ],
)
def test_ordinary_text_stays(text: str) -> None:
    assert hide_logins(text) == text


def _tool(script: str) -> list[str]:
    return [sys.executable, "-c", script]


def test_a_failed_tool_that_writes_bytes_that_are_not_text() -> None:
    script = (
        "import sys; sys.stderr.buffer.write("
        f"b'\\xff\\xfe https://{USER}:' + b'{WORD}' + b'@example.invalid'); sys.exit(3)"
    )

    result = tool_output.run(_tool(script), hide=hide_logins, errors="replace")

    assert result.returncode == 3
    assert WORD not in result.stderr and "***@example.invalid" in result.stderr


def test_a_tool_that_runs_too_long_shows_no_sign_in() -> None:
    address = f"https://{USER}:{WORD}@example.invalid"
    script = "import sys, time; print(sys.argv[1], flush=True); time.sleep(30)"

    with pytest.raises(subprocess.TimeoutExpired) as caught:
        tool_output.run([*_tool(script), address], hide=hide_logins, timeout=2)

    error = caught.value
    shown = f"{error} {error.cmd} {error.output} {error.stderr}"
    assert WORD not in shown and error.__context__ is None
