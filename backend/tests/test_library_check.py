"""Asking for an optional library from several threads at once never fails."""

from __future__ import annotations

import importlib
import threading
import time

import pytest

from app import library_check


def test_threads_at_once_never_clear_the_importers_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inside, overlaps, failures = [], [], []

    def clear() -> None:
        inside.append(1)
        if len(inside) > 1:
            overlaps.append(1)
        time.sleep(0.001)
        inside.pop()

    monkeypatch.setattr(importlib, "invalidate_caches", clear)

    def ask() -> None:
        try:
            for _ in range(20):
                assert not library_check.installed("no_such_library_here")
                library_check.look_again()
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not overlaps and not failures


def test_the_importers_are_left_alone_when_the_library_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleared: list[int] = []
    monkeypatch.setattr(importlib, "invalidate_caches", lambda: cleared.append(1))

    assert library_check.installed("json")
    assert not cleared


def test_a_key_error_from_python_never_fails_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise KeyError("some.zip")

    monkeypatch.setattr(importlib, "invalidate_caches", broken)

    library_check.look_again()
    assert not library_check.installed("no_such_library_here")
