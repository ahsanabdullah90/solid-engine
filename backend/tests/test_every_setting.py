"""Every setting the screens can change, at and beyond its limits.

The list is read from the code, so a new setting is covered by itself.
"""

from typing import Any

import pytest

from app.services.runtime_settings import (
    RUNTIME_KEYS,
    RuntimeSettingError,
    update_runtime_settings,
    validate_runtime_value,
)

NUMBERS = [k for k, spec in RUNTIME_KEYS.items() if spec.kind is not bool]
SWITCHES = [k for k, spec in RUNTIME_KEYS.items() if spec.kind is bool]
WRONG: list[Any] = ["", "5", None, [], {}, float("nan")]


def _refused_values(key: str) -> list[Any]:
    spec = RUNTIME_KEYS[key]
    if spec.kind is bool:
        return ["", "true", 0, 1, None, []]
    assert spec.minimum is not None and spec.maximum is not None
    step = 1 if spec.kind is int else 0.01
    values = [*WRONG, True, False, spec.minimum - step, spec.maximum + step]
    values += [float("inf"), float("-inf")]
    if spec.kind is int:
        values.append(spec.minimum + 0.5)
    return values


class _Untouchable:
    """A database that must not be asked for anything."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a refused change reached the database: {name}")


def test_each_kind_of_setting_is_covered() -> None:
    assert {spec.kind for spec in RUNTIME_KEYS.values()} <= {int, float, bool}


@pytest.mark.parametrize("key", NUMBERS)
def test_the_smallest_and_largest_are_taken(key: str) -> None:
    spec = RUNTIME_KEYS[key]
    for limit in (spec.minimum, spec.maximum):
        taken = validate_runtime_value(key, limit)
        assert taken == limit and type(taken) is spec.kind


@pytest.mark.parametrize("key", SWITCHES)
@pytest.mark.parametrize("value", [True, False])
def test_a_switch_takes_both(key: str, value: bool) -> None:
    assert validate_runtime_value(key, value) is value


@pytest.mark.parametrize(
    ("key", "value"),
    [(k, v) for k in RUNTIME_KEYS for v in _refused_values(k) if v is not None],
)
async def test_a_refused_value_changes_nothing(key: str, value: Any) -> None:
    other = next(k for k in RUNTIME_KEYS if k != key)
    with pytest.raises(RuntimeSettingError):
        validate_runtime_value(key, value)
    # Together with a good change: that one is not written either.
    with pytest.raises(RuntimeSettingError):
        await update_runtime_settings(_Untouchable(), {other: None, key: value})  # type: ignore[arg-type]


async def test_a_setting_that_does_not_exist_is_refused() -> None:
    with pytest.raises(RuntimeSettingError):
        await update_runtime_settings(_Untouchable(), {"database_url": "x"})  # type: ignore[arg-type]
