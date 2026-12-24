"""Unknown-option and unknown-command checks with did-you-mean hints."""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection, Iterable, Sequence
from typing import Any, cast

from karu.console._args import NEGATIVE_NUMBER_RE

__all__ = [
    "GLOBAL_OPTIONS",
    "accepted_options",
    "unknown_command_message",
    "unknown_option",
    "value_options",
]

GLOBAL_OPTIONS = frozenset({"force", "isolated", "show", "help", "h"})

_USAGE_OPTION_RE = re.compile(r"(?<![\w-])--?([A-Za-z][\w-]*)")
# ``--limit=<n>`` or ``--limit <n>`` in a usage line: the option takes a value.
_USAGE_VALUE_RE = re.compile(r"(?<![\w-])--?([A-Za-z][\w-]*)(?:=| <)")
_MISSING = object()

# Commands known from other frameworks that Karu leaves out on purpose, with what to use.
_REMOVED_HINTS = {
    "migrate:rollback": (
        "Karu migrations are forward-only (there is no down()). Write a new migration "
        "to undo a change, or use migrate:fresh to rebuild a development database."
    ),
    "migrate:reset": "Karu migrations are forward-only; use migrate:fresh in development.",
    "migrate:refresh": "Karu migrations are forward-only; use migrate:fresh in development.",
}


def accepted_options(command: Any) -> frozenset[str] | None:
    """Option names ``command`` accepts, or ``None`` when it does not validate options."""
    declared = getattr(command, "accepted_options", _MISSING)
    if declared is None:
        return None
    if declared is not _MISSING:
        return frozenset(str(name).lstrip("-") for name in cast("Iterable[Any]", declared))
    usage = getattr(command, "usage", None)
    if not usage:
        return None
    lines: Iterable[str] = (usage,) if isinstance(usage, str) else usage
    in_usage = {m.group(1) for line in lines for m in _USAGE_OPTION_RE.finditer(str(line))}
    return value_options(command) | in_usage


def value_options(command: Any) -> frozenset[str]:
    """Option names that take a value: ``command.value_options``, else read from ``usage``."""
    declared = getattr(command, "value_options", None)
    if declared is not None:
        return frozenset(str(name).lstrip("-") for name in declared)
    usage = getattr(command, "usage", None) or ()
    lines: Iterable[str] = (usage,) if isinstance(usage, str) else usage
    return frozenset(m.group(1) for line in lines for m in _USAGE_VALUE_RE.finditer(str(line)))


def _option_tokens(args: Sequence[str]) -> Iterable[tuple[str, str]]:
    for arg in args:
        if arg == "--":
            return
        if not arg.startswith("-") or arg == "-" or NEGATIVE_NUMBER_RE.match(arg):
            continue
        name = arg.lstrip("-").partition("=")[0]
        if name:
            yield arg.partition("=")[0], name


def unknown_option(command: Any, args: Sequence[str]) -> str | None:
    """Return an error message for the first unknown option in ``args`` (None when valid)."""
    allowed = accepted_options(command)
    if allowed is None:
        return None
    for token, name in _option_tokens(args):
        if name in allowed or name in GLOBAL_OPTIONS:
            continue
        message = f'The "{token}" option does not exist for "{command.name}".'
        close = difflib.get_close_matches(name, sorted(allowed), n=1, cutoff=0.6)
        if close:
            dashes = "-" if len(close[0]) == 1 else "--"
            message += f' Did you mean "{dashes}{close[0]}"?'
        usage = getattr(command, "usage", None)
        if isinstance(usage, str) and usage:
            message += f" Usage: {usage}"
        return message
    return None


def unknown_command_message(name: str, known: Collection[str]) -> str:
    """``Unknown command`` error with a did-you-mean suggestion or a removed-command hint."""
    message = f"Unknown command: {name}"
    hint = _REMOVED_HINTS.get(name)
    if hint is not None:
        return f"{message}. {hint}"
    close = difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.6)
    if close:
        message += ". Did you mean " + " or ".join(f'"{c}"' for c in close) + "?"
    return message
