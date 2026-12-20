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
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(ws, **params)
    sig_params = list(sig.parameters.values())
    if not sig_params:
        return fn()
    pos_params = [
        p
        for p in sig_params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_var_pos = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in sig_params)
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig_params)
    kw_only_names = {p.name for p in sig_params if p.kind is inspect.Parameter.KEYWORD_ONLY}
    if not pos_params and not has_var_pos:
        kw_args = params if has_var_kw else {k: v for k, v in params.items() if k in kw_only_names}
        return fn(**kw_args)
    kw_args = {k: v for k, v in params.items() if k in kw_only_names}
    if has_var_kw:
        first_pos = (
            pos_params[0].name
            if pos_params and pos_params[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
            else None
        )
        if first_pos is not None and first_pos in params:
            return fn(**params)
        return fn(ws, **params)
    if has_var_pos:
        named_pos_after = {
            p.name
            for p in pos_params[1:]
            if p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD and p.name in params
        }
        used = set(kw_only_names) | named_pos_after
        remaining = iter(v for k, v in params.items() if k not in used)
        pos_values: list[str] = []
        for p in pos_params[1:]:
            if p.name in named_pos_after:
                pos_values.append(params[p.name])
            elif (nxt := next(remaining, None)) is not None:
                pos_values.append(nxt)
        pos_values.extend(remaining)
        return fn(ws, *pos_values, **kw_args)
    if len(pos_params) == 1 and not kw_only_names:
        return fn(ws)
    named_pos = {
        p.name for p in pos_params[1:] if p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    }
    accepted_kw = named_pos | kw_only_names
    if params and set(params).issubset(accepted_kw):
        return fn(ws, **params)
    pos_values = [v for k, v in params.items() if k not in kw_only_names]
    return fn(ws, *pos_values, **kw_args)


_CHANNEL_NAME_RE = re.compile(r"[A-Za-z0-9_\-=@,.;]{1,200}")


def is_valid_channel_name(value: object) -> bool:
    """Return True for 1-200 chars of ASCII letters, digits and ``_ - = @ , . ;`` (no ``:``)."""
    return isinstance(value, str) and _CHANNEL_NAME_RE.fullmatch(value) is not None
