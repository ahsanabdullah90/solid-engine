from __future__ import annotations

import errno

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from app.services import pc_faults


def _db_error(error_type: type[DBAPIError], state: str | None = None) -> DBAPIError:
    orig = Exception("database error")
    if state is not None:
        orig.sqlstate = state
    return error_type("SELECT 1", {}, orig)


# Written out, not read from the code: a state dropped or widened there must be noticed.
@pytest.mark.parametrize("state", ["08006", "53100", "57P01", "58030", "XX000"])
def test_a_database_fault_state_waits(state: str) -> None:
    assert pc_faults.cause(_db_error(OperationalError, state)) == pc_faults.WAIT


# 57014 (a cancelled statement) is next to the states of a stopping server, but is not one.
@pytest.mark.parametrize("state", ["23505", "57014"])
def test_another_database_state_is_the_files_fault(state: str) -> None:
    assert pc_faults.cause(_db_error(OperationalError, state)) is None


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [
        (InterfaceError, pc_faults.WAIT),
        (OperationalError, pc_faults.WAIT),
        (DBAPIError, None),
    ],
)
def test_a_database_error_without_a_state(
    error_type: type[DBAPIError], expected: str | None
) -> None:
    assert pc_faults.cause(_db_error(error_type)) == expected


@pytest.mark.parametrize(
    "exc",
    [
        MemoryError(),
        OSError(errno.ENOMEM, "out of memory"),
    ],
)
def test_running_out_of_memory_is_memory(exc: BaseException) -> None:
    assert pc_faults.cause(exc) == pc_faults.MEMORY


@pytest.mark.parametrize(
    "exc",
    [
        OSError(errno.ENOSPC, "disk full"),
        OSError(errno.EDQUOT, "quota exceeded"),
    ],
)
def test_a_full_disk_waits(exc: OSError) -> None:
    assert pc_faults.cause(exc) == pc_faults.WAIT


def test_a_windows_full_disk_waits() -> None:
    exc = OSError(errno.EIO, "disk full")
    exc.winerror = 112  # type: ignore[attr-defined]
    assert pc_faults.cause(exc) == pc_faults.WAIT


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("lost connection"),
        RedisConnectionError("lost connection"),
    ],
)
def test_a_lost_connection_waits(exc: BaseException) -> None:
    assert pc_faults.cause(exc) == pc_faults.WAIT


def test_a_psycopg_operational_error_waits() -> None:
    error_type = type("OperationalError", (Exception,), {"__module__": "psycopg.errors"})
    assert pc_faults.cause(error_type("server closed")) == pc_faults.WAIT


def test_an_operational_error_of_another_library_is_not_the_databases() -> None:
    error_type = type("OperationalError", (Exception,), {"__module__": "sqlite3"})
    assert pc_faults.cause(error_type("database is locked")) is None


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("broken file"),
        PermissionError(errno.EACCES, "denied"),
    ],
)
def test_a_file_error_is_the_files_fault(exc: Exception) -> None:
    assert pc_faults.cause(exc) is None
