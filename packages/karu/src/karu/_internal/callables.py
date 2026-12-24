"""Helpers for calling user callbacks that may be async or take optional arguments."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

__all__ = [
    "await_if_needed",
    "call_with_accepted",
    "callable_name",
    "resolve_option_or_factory",
    "takes_positional",
]


async def await_if_needed(result: Any) -> Any:
    """Return ``result``, awaited first if the callback that made it was async."""
    return await result if inspect.isawaitable(result) else result


def callable_name(fn: Any) -> str:
    """Return a readable name for ``fn``, which may be a function, a partial or an instance."""
    name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None)
    return str(name or type(fn).__qualname__)


def _positional(fn: Callable[..., Any]) -> list[inspect.Parameter] | None:
    """The positional parameters of ``fn``; ``None`` if it takes ``*args``.

    Raises ``TypeError`` or ``ValueError`` for a callable without a readable signature.
    """
    params = inspect.signature(fn).parameters.values()
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return None
    return [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]


def call_with_accepted(fn: Callable[..., Any], *args: Any) -> Any:
    """Call ``fn`` with as many of ``args`` as it has positional parameters for."""
    try:
        positional = _positional(fn)
    except (TypeError, ValueError):
        positional = None
    return fn(*args) if positional is None else fn(*args[: len(positional)])


def resolve_option_or_factory(opt: Any, app: Any) -> Any:
    """Resolve an Options backend value that may be an instance or ``Callable[[App], T]``."""
    return opt(app) if callable(opt) else opt


def takes_positional(
    fn: Callable[..., Any], count: int, *, default: bool, optional: bool = False
) -> bool:
    """Whether ``fn`` asks for at least ``count`` positional arguments (or takes ``*args``).

    Parameters with a default count only with ``optional=True``, so an unrelated ``status=403`` is
    never filled in. ``default`` is the answer for a callable without a readable signature.
    """
    try:
        positional = _positional(fn)
    except (TypeError, ValueError):
        return default
    if positional is None:
        return True
    return sum(optional or p.default is p.empty for p in positional) >= count
