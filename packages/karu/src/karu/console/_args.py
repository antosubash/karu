"""Shared CLI flag and positional argument parsing helpers for console commands."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from datetime import timedelta
from typing import Literal, overload

from karu import dates as karu_dates

__all__ = ["duration_flag", "flag_value", "has_flag", "parse_options", "positional_args"]


_NEGATIVE_NUMBER_RE = re.compile(r"-\.?\d")


def is_value(arg: str) -> bool:
    """Whether ``arg`` can be an option's value: not another option, but ``-5`` and ``-`` are."""
    return not arg.startswith("-") or arg == "-" or _NEGATIVE_NUMBER_RE.match(arg) is not None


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
        karu_dates.now() - duration  # overflows when it reaches back before the first date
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


def parse_options(
    args: Sequence[str], *, value_options: Collection[str] = ()
) -> dict[str, str | bool]:
    """Map ``--name=value`` to ``{"name": "value"}`` and a bare ``--flag``/``-f`` to ``True``.

    ``--limit 5`` gives ``{"limit": "5"}`` when ``limit`` is in ``value_options``. For any other
    option the next argument could be a positional, so it is left alone and the option is
    ``True``. Everything after ``--`` is ignored.
    """
    options: dict[str, str | bool] = {}
    skip_next = False
    for idx, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            break
        if not arg.startswith("-") or arg == "-":
            continue
        name, sep, value = arg.lstrip("-").partition("=")
        if not name:
            continue
        if not sep and name in value_options and idx + 1 < len(args) and is_value(args[idx + 1]):
            options[name] = args[idx + 1]
            skip_next = True
        else:
            options[name] = value if sep else True
    return options
