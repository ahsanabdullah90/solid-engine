"""The vault's key work: its cost, and that files sealed with the older cost still open."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from app.modules.vault import personal_vault

PASSPHRASE = "a long enough passphrase"


def _header(sealed: Path) -> dict:
    data = sealed.read_bytes()
    start = len(personal_vault.MAGIC) + 4
    (length,) = struct.unpack(">I", data[len(personal_vault.MAGIC) : start])
    return json.loads(data[start : start + length])


def _seal(folder: Path, name: str) -> Path:
    plain = folder / name
    plain.write_text("deed of the house")
    sealed = folder / f"{name}.sealed"
    personal_vault.encrypt_file_aes_gcm(plain, sealed, PASSPHRASE)
    return sealed


def test_a_new_file_is_sealed_with_the_higher_cost(tmp_path: Path) -> None:
    sealed = _seal(tmp_path, "new.txt")
    assert _header(sealed)["n"] == 2**17
    assert personal_vault.opens_with(sealed, PASSPHRASE) is True
    assert personal_vault.opens_with(sealed, "another passphrase") is False


def test_a_file_sealed_with_the_older_cost_still_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as before:
        before.setattr(personal_vault, "SCRYPT_N", 2**15)
        sealed = _seal(tmp_path, "old.txt")
    assert _header(sealed)["n"] == 2**15
    out = tmp_path / "back.txt"
    personal_vault.decrypt_file_aes_gcm(sealed, out, PASSPHRASE)
    assert out.read_text() == "deed of the house"
