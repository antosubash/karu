"""Channel-pattern compilation and flexible authorizer invocation for the Reverb hub."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

__all__ = [
    "RESTRICTED_PREFIXES",
    "ChannelAuthFn",
    "ChannelAuthResult",
    "compile_channel_pattern",
    "invoke_authorizer",
    "is_valid_channel_name",
]

type ChannelAuthResult = bool | Mapping[str, Any]
type ChannelAuthFn = Callable[..., ChannelAuthResult | Awaitable[ChannelAuthResult]]

_TOKEN_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}|\*")
RESTRICTED_PREFIXES = ("private-", "presence-")


def compile_channel_pattern(pattern: str) -> re.Pattern[str]:
    parts: list[str] = ["^"]
    pos = 0
    for match in _TOKEN_RE.finditer(pattern):
        parts.append(re.escape(pattern[pos : match.start()]))
        param = match.group(1)
        if param is not None:
            parts.append(f"(?P<{param}>[^.]+)")
        else:
            parts.append(".*")
        pos = match.end()
    parts.append(re.escape(pattern[pos:]))
    parts.append(r"\Z")
    return re.compile("".join(parts))


def invoke_authorizer(
    fn: ChannelAuthFn,
    ws: Any,
    params: dict[str, str],
) -> ChannelAuthResult | Awaitable[ChannelAuthResult]:
    """Call ``fn`` with the requester and the pattern's parameters, however it declares them.

    The requester is the first positional argument. A parameter goes to the argument of the
    same name; the others fill the remaining arguments in pattern order. ``fn(ws)`` and
    ``fn()`` may ignore the parameters; any other mismatch raises ``TypeError``.
    """
    try:
        declared = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return fn(ws, **params)
    kinds = {p.kind for p in declared}
    positional = [p for p in declared if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    keyword_only = {p.name for p in declared if p.kind is p.KEYWORD_ONLY}
    takes_any_keyword = inspect.Parameter.VAR_KEYWORD in kinds
    by_keyword = {k: v for k, v in params.items() if takes_any_keyword or k in keyword_only}
    if not positional and inspect.Parameter.VAR_POSITIONAL not in kinds:
        return fn(**by_keyword)
    if takes_any_keyword:
        first = positional[0] if positional else None
        if first and first.kind is first.POSITIONAL_OR_KEYWORD and first.name in params:
            return fn(**params)  # the first argument asks for a parameter, not the requester
        return fn(ws, **params)
    if len(declared) == 1 and positional:
        return fn(ws)

    named = {p.name for p in positional[1:] if p.kind is p.POSITIONAL_OR_KEYWORD}
    unnamed = [v for k, v in params.items() if k not in named | keyword_only]
    args: list[Any] = []
    for p in positional[1:]:
        if p.name in named and p.name in params:
            args.append(params[p.name])
        elif unnamed:
            args.append(unnamed.pop(0))
        elif p.default is not p.empty:
            args.append(p.default)
        else:
            raise TypeError(f"Channel authorizer argument {p.name!r} matches no pattern parameter.")
    return fn(ws, *args, *unnamed, **by_keyword)


_CHANNEL_NAME_RE = re.compile(r"[A-Za-z0-9_\-=@,.;]{1,200}")


def is_valid_channel_name(value: object) -> bool:
    """Return True for 1-200 chars of ASCII letters, digits and ``_ - = @ , . ;`` (no ``:``)."""
    return isinstance(value, str) and _CHANNEL_NAME_RE.fullmatch(value) is not None
