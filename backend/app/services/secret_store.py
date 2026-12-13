"""Small local secret store for the restic repository password (never in the DB or logs).

Windows: Data Protection API (DPAPI) via ``ctypes``, current-user scope, so the file is useless on
another account or computer. Other systems: a file readable by the owner only (mode 0600).
Files live under ``.solid_cache/secrets/`` (git-ignored).
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

SECRETS_DIR = Path(__file__).resolve().parents[2] / ".solid_cache" / "secrets"
_ENTROPY = b"solid-engine-secret-store-v1"


class SecretStoreError(RuntimeError):
    """A secret could not be stored or read."""


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes) -> tuple[_Blob, object]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """Run CryptProtectData / CryptUnprotectData (current-user scope)."""
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    blob_in, keep_in = _to_blob(data)
    blob_entropy, keep_entropy = _to_blob(_ENTROPY)
    blob_out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # Both calls share one argument layout: (in, description, entropy, reserved, prompt, flags, out).
    ok = fn(
        ctypes.byref(blob_in),
        None,
        ctypes.byref(blob_entropy),
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    del keep_in, keep_entropy
    if not ok:
        raise SecretStoreError("Windows could not protect or unprotect the secret.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _protect(data: bytes) -> bytes:
    return _dpapi(data, protect=True)


def _unprotect(data: bytes) -> bytes:
    return _dpapi(data, protect=False)


def _is_windows() -> bool:
    return sys.platform == "win32"


def _path(name: str, base: Path | None) -> Path:
    if not name or any(c in name for c in "/\\.") or not name.replace("_", "").isalnum():
        raise SecretStoreError("Secret names may only use letters, digits and underscores.")
    return (base or SECRETS_DIR) / f"{name}.secret"


def store_secret(name: str, value: str, *, base: Path | None = None) -> Path:
    """Save a secret; overwrites an earlier value of the same name."""
    path = _path(name, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = value.encode("utf-8")
    if _is_windows():
        path.write_bytes(_protect(raw))
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.chmod(path, 0o600)
    return path


def read_secret(name: str, *, base: Path | None = None) -> str | None:
    """Return the stored secret, or None when it was never saved."""
    path = _path(name, base)
    if not path.is_file():
        return None
    data = path.read_bytes()
    return (_unprotect(data) if _is_windows() else data).decode("utf-8")


def has_secret(name: str, *, base: Path | None = None) -> bool:
    return _path(name, base).is_file()


def delete_secret(name: str, *, base: Path | None = None) -> bool:
    """Remove a stored secret file if present. Returns True when a file was removed."""
    path = _path(name, base)
    if not path.is_file():
        return False
    path.unlink()
    return True
