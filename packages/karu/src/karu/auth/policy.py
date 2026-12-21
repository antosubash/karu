"""Fail-closed authorization policies with Decision, Ability[U], and GuestAbility[U]."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from karu._internal.errors import ForbiddenError, NotFoundError
from karu._internal.pending_auth import PendingAuthorization, PendingCheck
from karu.auth.via import user as current_user

__all__ = [
    "Ability",
    "Decision",
    "GuestAbility",
    "allow",
    "allows",
    "authorize",
    "check_ability",
    "denies",
    "deny",
    "deny_as_not_found",
    "deny_with_status",
]

_UNSET: Any = object()


@dataclass(frozen=True, slots=True)
class Decision:
    """Explicit authorization outcome returned by a policy callback."""

    allowed: bool
    message: str = ""
    status: int = 403


def allow(message: str = "") -> Decision:
    """Return an allowing authorization Decision."""
    return Decision(allowed=True, message=message, status=200)


def deny(message: str = "This action is unauthorized.") -> Decision:
    """Return a 403 denying authorization Decision."""
    return Decision(allowed=False, message=message, status=403)


def deny_as_not_found(message: str = "Not Found") -> Decision:
    """Return a 404 denying authorization Decision to avoid resource existence leaks."""
    return Decision(allowed=False, message=message, status=404)


def deny_with_status(status: int, message: str = "") -> Decision:
    """Return a denying authorization Decision with an explicit HTTP status code."""
    return Decision(allowed=False, message=message, status=int(status))


def _normalize_decision(result: Any, ability_name: str) -> Decision:
    if isinstance(result, Decision):
        return result
    if isinstance(result, bool):
        return allow() if result else deny()
    raise TypeError(
        f"Policy {ability_name!r} must return Decision | bool, got {type(result).__name__}."
    )


class Ability[U]:
    """Runtime callable wrapper declaring user_type and guest-access policy metadata."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        user_type: type[U] | None = None,
        allow_guest: bool = False,
        name: str | None = None,
    ) -> None:
        if not callable(fn):
            raise TypeError(f"Ability target must be callable, got {type(fn).__name__}.")
        self._fn = fn
        self.user_type: type[U] | None = user_type
        self.allow_guest: bool = bool(allow_guest)
        self.name: str = name or getattr(fn, "__qualname__", repr(fn))

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._fn(*args, **kwargs)


class GuestAbility[U](Ability[U]):
    """Runtime callable wrapper for policies that explicitly allow unauthenticated guests."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        user_type: type[U] | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(fn, user_type=user_type, allow_guest=True, name=name)


async def check_ability(ability: Ability[Any], *args: Any, user: Any = _UNSET) -> Decision:
    """Evaluate ability fail-closed and validate that it returns Decision | bool."""
    if not isinstance(ability, Ability):
        raise TypeError(f"Expected Ability or GuestAbility, got {type(ability).__name__}.")
    actor = current_user() if user is _UNSET else user
    if actor is None and not ability.allow_guest:
        return deny("Authentication required.")
    if (
        actor is not None
        and ability.user_type is not None
        and not isinstance(actor, ability.user_type)
    ):
        return deny("This action is unauthorized.")
    result = ability(actor, *args)
    if inspect.isawaitable(result):
        result = await result
    return _normalize_decision(result, ability.name)


async def _authorize(ability: Ability[Any], args: tuple[Any, ...], user: Any) -> None:
    decision = await check_ability(ability, *args, user=user)
    if decision.allowed:
        return
    if decision.status == 404:
        raise NotFoundError(decision.message or "Not Found")
    raise ForbiddenError(
        decision.message or "This action is unauthorized.",
        status_code=decision.status,
    )


def _label(fn: str, ability: Any) -> str:
    return f"{fn}({getattr(ability, 'name', type(ability).__name__)})"


def authorize(ability: Ability[Any], *args: Any, user: Any = _UNSET) -> PendingAuthorization:
    """Authorize ability or raise ForbiddenError / NotFoundError matching decision.status.

    Must be awaited: ``await authorize(policies.update, post)``. A call that is never awaited
    is detected when the handler returns and the request fails closed with a ``500``.
    """
    return PendingAuthorization(
        _label("authorize", ability), lambda: _authorize(ability, args, user)
    )


async def _allowed(ability: Ability[Any], args: tuple[Any, ...], user: Any, want: bool) -> bool:
    return (await check_ability(ability, *args, user=user)).allowed is want


def allows(ability: Ability[Any], *args: Any, user: Any = _UNSET) -> PendingCheck:
    """Return True if ability allows the current (or supplied) user (``await allows(...)``)."""
    return PendingCheck(_label("allows", ability), lambda: _allowed(ability, args, user, True))


def denies(ability: Ability[Any], *args: Any, user: Any = _UNSET) -> PendingCheck:
    """Return True if ability denies the current (or supplied) user (``await denies(...)``)."""
    return PendingCheck(_label("denies", ability), lambda: _allowed(ability, args, user, False))
