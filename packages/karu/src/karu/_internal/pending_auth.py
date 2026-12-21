"""Fail-closed awaitables for authorization checks that cannot be skipped by a missing ``await``.

``authorize()`` returns a :class:`PendingAuthorization` that registers itself on the active
UnitScope when created. The HTTP kernel calls :func:`raise_if_unawaited` after the route handler
returns: an authorization that was created but never awaited turns the response into a ``500``
(in every environment) instead of silently allowing the request. ``allows()`` / ``denies()``
return a :class:`PendingCheck` whose truthiness raises, so ``if allows(...)`` cannot pass.
"""

from __future__ import annotations

import warnings
from collections.abc import Awaitable, Callable, Coroutine, Generator
from typing import Any

from karu._internal.errors import KaruError
from karu._internal.scope import UnitScope, current_unit

__all__ = [
    "PendingAuthorization",
    "PendingCheck",
    "UnawaitedAuthorizationError",
    "raise_if_unawaited",
]

_PENDING_KEY = "karu.auth.pending_authorizations"
_HINT = "Write `await authorize(...)`; a check that is not awaited never runs."


class UnawaitedAuthorizationError(KaruError):
    """An ``authorize(...)`` call was never awaited, so the request is refused (HTTP 500)."""

    reason = "authorization-not-awaited"


class _Pending[T]:
    __slots__ = ("_awaited", "_factory", "_label")

    def __init__(self, label: str, factory: Callable[[], Coroutine[Any, Any, T]]) -> None:
        self._label = label
        self._factory = factory
        self._awaited = False

    def __await__(self) -> Generator[Any, None, T]:
        self._mark_awaited()
        return self._factory().__await__()

    def _mark_awaited(self) -> None:
        self._awaited = True

    def __del__(self) -> None:
        if not self._awaited:
            warnings.warn(
                f"{self._label} was never awaited, so the check did not run. {_HINT}",
                RuntimeWarning,
                stacklevel=2,
            )

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._label}>"


class PendingAuthorization(_Pending[None], Awaitable[None]):
    """Awaitable returned by ``authorize()``; tracked on the UnitScope until awaited."""

    __slots__ = ("_unit",)

    def __init__(self, label: str, factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
        super().__init__(label, factory)
        self._unit: UnitScope | None = current_unit()
        if self._unit is not None:
            pending = self._unit.get_extra(_PENDING_KEY)
            if not isinstance(pending, list):
                pending = []
                self._unit.set_extra(_PENDING_KEY, pending)
            pending.append(self)

    def _mark_awaited(self) -> None:
        super()._mark_awaited()
        pending = self._unit.get_extra(_PENDING_KEY) if self._unit is not None else None
        if isinstance(pending, list) and self in pending:
            pending.remove(self)


class PendingCheck(_Pending[bool], Awaitable[bool]):
    """Awaitable returned by ``allows()`` / ``denies()``; using it as a bool raises."""

    __slots__ = ()

    def __bool__(self) -> bool:
        self._awaited = True  # the TypeError below is the signal; skip the GC warning
        raise TypeError(f"{self._label} must be awaited before it is used as a bool. {_HINT}")


def raise_if_unawaited(unit: UnitScope | None) -> None:
    """Raise UnawaitedAuthorizationError if an ``authorize()`` on ``unit`` was never awaited."""
    if unit is None:
        return
    pending = unit.get_extra(_PENDING_KEY)
    if not isinstance(pending, list) or not pending:
        return
    labels = ", ".join(sorted({p._label for p in pending}))
    for item in pending:
        item._awaited = True  # reported here; do not warn again on GC
    pending.clear()
    raise UnawaitedAuthorizationError(
        f"{labels} was called without `await`, so the authorization never ran; "
        f"the request was refused. {_HINT}"
    )
