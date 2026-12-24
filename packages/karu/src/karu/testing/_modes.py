"""TestClient request modes: ``acting_as`` session identity, ``without_csrf``, travel coercion."""

from __future__ import annotations

from collections.abc import Callable, MutableMapping
from datetime import datetime, timedelta
from typing import Any, Self

from karu._internal.clock import FrozenClock
from karu.auth.contracts import user_type_name
from karu.session._csrf import CSRF_SKIP_SCOPE_KEY
from karu.session.session import (
    SESSION_ACT_AS_SCOPE_KEY,
    SESSION_ACT_AS_TYPE_SCOPE_KEY,
)

__all__ = ["ClientModes", "Restore", "coerce_travel"]


class Restore:
    """Applied-immediately client setting; also a context manager that restores on exit."""

    def __init__(self, restore: Callable[[], None]) -> None:
        self._restore = restore

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self._restore()


def coerce_travel(value: Any) -> timedelta | datetime:
    """Accept timedelta/datetime or a number of seconds; raise TypeError for anything else."""
    if isinstance(value, (timedelta, datetime)):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return timedelta(seconds=value)
    raise TypeError(
        "travel() expects a timedelta, a datetime, or a number of seconds, "
        f"got {type(value).__name__}."
    )


def _auth_id(user: Any) -> int | str:
    if isinstance(user, (int, str)) and not isinstance(user, bool):
        return user
    auth_id = getattr(user, "auth_id", None)
    if callable(auth_id):
        found = auth_id()
        if isinstance(found, (int, str)) and not isinstance(found, bool):
            return found
    raise TypeError(
        "acting_as() expects a user with an auth_id() method (Authenticatable), "
        f"a raw user id, or None; got {type(user).__name__}."
    )


class ClientModes:
    """Mixin giving ``TestClient`` per-request ASGI scope flags (testing-only, never server-set)."""

    _acting_as_id: int | str | None = None
    _acting_as_type: str | None = None
    _csrf_disabled: bool = False
    _clock: FrozenClock

    def travel(self, delta_or_dt: timedelta | datetime | float) -> datetime:
        """Advance the frozen clock by a timedelta, to a datetime, or by N seconds."""
        return self._clock.travel(coerce_travel(delta_or_dt))

    def freeze_time(self, dt: datetime | None = None) -> datetime:
        return self._clock.freeze(dt)

    def acting_as(self, user: Any | None) -> Restore:
        """Authenticate following requests as ``user`` through the app's session/guard.

        The session middleware seeds ``session.user_id`` for every request, so the app's real
        guard (``Authenticate(guard)``, ``SessionGuard.authenticate_request``) resolves the user
        with no login round trip. Applies immediately (until ``acting_as(None)``) and works as a
        context manager restoring the previous identity. Accepts an ``Authenticatable``, a raw
        user id, or ``None`` to clear. A raw id passes any guard; a user object only passes guards
        for its own type. Needs ``StartSession`` in the route's middleware stack.
        """
        previous = self._acting_as_id, self._acting_as_type
        self._acting_as_id = None if user is None else _auth_id(user)
        self._acting_as_type = None if isinstance(user, int | str | None) else user_type_name(user)

        def _restore() -> None:
            self._acting_as_id, self._acting_as_type = previous

        return Restore(_restore)

    def without_csrf(self) -> Restore:
        """Skip ``ValidateCSRFToken`` for following requests (context manager restores).

        CSRF stays enforced by default so security tests remain honest.
        """
        previous = self._csrf_disabled
        self._csrf_disabled = True

        def _restore() -> None:
            self._csrf_disabled = previous

        return Restore(_restore)

    def _apply_request_modes(self, scope: MutableMapping[str, Any]) -> None:
        if self._acting_as_id is not None:
            scope[SESSION_ACT_AS_SCOPE_KEY] = self._acting_as_id
            scope[SESSION_ACT_AS_TYPE_SCOPE_KEY] = self._acting_as_type
        if self._csrf_disabled:
            scope[CSRF_SKIP_SCOPE_KEY] = True
