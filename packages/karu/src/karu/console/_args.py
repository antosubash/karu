"""Shared CLI flag and positional argument parsing helpers for console commands."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import timedelta
from typing import Literal, overload

from karu import date as karu_date

__all__ = ["duration_flag", "flag_value", "has_flag", "parse_options", "positional_args"]


def flag_value(args: Sequence[str], name: str, default: str | None = None) -> str | None:
    """Return the value for ``--name=val`` or ``--name val``, else ``default``."""
    prefix = f"{name}="
    for idx, arg in enumerate(args):
        if arg == "--":
            break
        if arg == name and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return default


type DurationUnit = Literal["hours", "days"]


@overload
def duration_flag(
    args: Sequence[str], name: str, unit: DurationUnit, default: str
) -> timedelta: ...


@overload
def duration_flag(
    args: Sequence[str], name: str, unit: DurationUnit, default: None = None
) -> timedelta | None: ...


def duration_flag(
    args: Sequence[str], name: str, unit: DurationUnit, default: str | None = None
) -> timedelta | None:
    """Return the number given for ``name`` as a duration; ``ValueError`` unless it is 0 or more."""
    raw = flag_value(args, name, default)
    if raw is None:
        return None
    try:
        duration = timedelta(**{unit: float(raw)})
        karu_date.now() - duration  # overflows when it reaches back before the first date
    except (ValueError, OverflowError):
        duration = timedelta(-1)
    if duration < timedelta(0):
        raise ValueError(f"Invalid {name} value: {raw!r}.")
    return duration


def has_flag(args: Sequence[str], name: str) -> bool:
    """Return True when the exact flag token ``name`` appears in ``args`` before ``--``."""
    for arg in args:
        if arg == "--":
            break
        if arg == name:
            return True
    return False


def positional_args(args: Sequence[str], *, value_flags: Collection[str] = ()) -> list[str]:
    """Return non-flag positional arguments, skipping values following ``value_flags``."""
    result: list[str] = []
    skip_next = False
    value_flag_set = frozenset(value_flags)
    for idx, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            result.extend(args[idx + 1 :])
            break
        if arg in value_flag_set:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        result.append(arg)
    return result


def parse_options(args: Sequence[str]) -> dict[str, str | bool]:
    """Map ``--name=value`` to ``{"name": "value"}`` and a bare ``--flag``/``-f`` to ``True``.

    Space-separated values (``--limit 5``) stay ambiguous with positionals, so they are not
    consumed here; read them with :func:`flag_value`. Everything after ``--`` is ignored.
    """
    options: dict[str, str | bool] = {}
    for arg in args:
        if arg == "--":
            break
        if not arg.startswith("-") or arg == "-":
            continue
        name, sep, value = arg.lstrip("-").partition("=")
        if name:
            options[name] = value if sep else True
    return options
