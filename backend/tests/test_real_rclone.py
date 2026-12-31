"""Uploading and listing with the real rclone: CI installs it, other computers skip these.

The cloud place is `rclone serve webdav` on this computer. Nothing leaves it.
"""

from __future__ import annotations

import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.modules.cloud_storage import cloud_reconciliation as cloud
from app.services import rclone

pytestmark = pytest.mark.skipif(not rclone.available(), reason="rclone is not installed")

URDU = "رپورٹ.txt"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The folder behind the remote `dav:`; `plain:` is the same folder without a server."""
    folder, config = tmp_path / "server", tmp_path / "rclone.conf"
    folder.mkdir()
    port = _free_port()
    config.write_text(
        f"[dav]\ntype = webdav\nurl = http://127.0.0.1:{port}\nvendor = other\n\n"
        f"[plain]\ntype = alias\nremote = {folder}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RCLONE_CONFIG", str(config))
    monkeypatch.setattr(cloud, "UPLOAD_DIR", tmp_path / "uploading")
    server = subprocess.Popen(
        ["rclone", "serve", "webdav", str(folder), "--addr", f"127.0.0.1:{port}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert time.monotonic() < deadline and server.poll() is None
                time.sleep(0.1)
        yield folder
    finally:
        server.terminate()
        server.wait(timeout=20)


def _file(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_an_upload_is_checked_by_its_hash(served: Path, tmp_path: Path) -> None:
    source = _file(tmp_path, URDU, "made-up text")
    result = cloud.upload_and_verify_via_rclone(source, "plain", f"docs/{URDU}", new_only=True)
    assert result["verified"] and result["remote_md5"] == result["local_md5"]
    assert (served / "docs" / URDU).read_bytes() == source.read_bytes()


@pytest.mark.parametrize("new_only", [False, True])
def test_a_server_that_gives_no_hashes_does_not_count_as_checked(
    served: Path, tmp_path: Path, new_only: bool
) -> None:
    source = _file(tmp_path, "a.txt", "made-up text")
    with pytest.raises(cloud.OffloadSafetyError, match="gives no checksum"):
        cloud.upload_and_verify_via_rclone(source, "dav", "docs/a.txt", new_only=new_only)
    # It did arrive; the app still does not rely on it.
    assert (served / "docs" / "a.txt").read_bytes() == source.read_bytes()


def test_the_listing_names_an_urdu_file(served: Path) -> None:
    (served / "docs").mkdir()
    (served / "docs" / URDU).write_text("made-up text", encoding="utf-8")
    listed = cloud.cloud_files_named("dav", f"docs/{URDU}")
    assert [(e["filename"], e["size_bytes"]) for e in listed] == [(URDU, 12)]
    assert [e["remote_path"] for e in rclone.fetch_rclone_inventory("dav")] == [f"docs/{URDU}"]


@pytest.mark.parametrize("remote", ["dav", "plain"])
def test_a_name_already_in_use_is_not_replaced(served: Path, tmp_path: Path, remote: str) -> None:
    (served / "docs").mkdir()
    (served / "docs" / "a.txt").write_text("what was there", encoding="utf-8")
    source = _file(tmp_path, "a.txt", "something else, of another length")
    with pytest.raises((cloud.OffloadSafetyError, cloud.CloudConnectorError)):
        cloud.upload_and_verify_via_rclone(source, remote, "docs/a.txt", new_only=True)
    assert (served / "docs" / "a.txt").read_text(encoding="utf-8") == "what was there"


def test_a_server_that_stops_answering_counts_as_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rclone, "STALL_SECONDS", 3)
    monkeypatch.setattr(cloud, "UPLOAD_DIR", tmp_path / "uploading")
    config = tmp_path / "rclone.conf"
    monkeypatch.setenv("RCLONE_CONFIG", str(config))
    source = _file(tmp_path, "a.txt", "made-up text")
    with socket.socket() as silent:  # takes the connection and never says anything
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        url = f"http://127.0.0.1:{silent.getsockname()[1]}"
        config.write_text(f"[dav]\ntype = webdav\nurl = {url}\nvendor = other\n", "utf-8")
        started = time.monotonic()
        with pytest.raises(rclone.CloudConnectorError, match="made no progress"):
            cloud.upload_and_verify_via_rclone(source, "dav", "a.txt")
    assert time.monotonic() - started < 30
    assert not (tmp_path / "uploading" / "a.txt").exists()  # the app's copy is gone too
