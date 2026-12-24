"""Shared CLI flag and positional argument parsing helpers for console commands."""

from __future__ import annotations

from collections.abc import Collection, Sequence

__all__ = ["flag_value", "has_flag", "parse_options", "positional_args"]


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
