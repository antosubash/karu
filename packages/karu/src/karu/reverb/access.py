"""Whose access a socket uses, and whose access has ended.

A socket stays open long after its user was checked. Each :class:`Connection` therefore records
the users it was let in as, so that :meth:`ChannelHub.end_access` can find it. A check that is
still on its way when access ends (a handshake, an authorizer, a signed token) carries the time
it was made, and :class:`EndedAccess` refuses it when it arrives.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu._internal.clock import SystemClock
from karu._internal.json import encode_json
from karu._internal.scope import current_unit

__all__ = [
    "ACCESS_LIFETIME",
    "Access",
    "AccessEndedError",
    "EndedAccess",
    "current_access",
    "current_user_key",
    "identity_key",
    "user_key",
]

ACCESS_LIFETIME = 300.0
"""Seconds a signed channel token is valid, and an ended access is remembered."""


class AccessEndedError(Exception):
    """The user was disconnected, or removed from the channel, after the check was made."""


@dataclass(frozen=True, slots=True)
class Access:
    """A finished check: the key of the user it was for (``""`` for a guest), and when it began."""

    user: str
    checked_at: float


def user_key(user: Any) -> str:
    """Name a user in tokens and between servers, without giving away their type or id."""
    from karu.auth.contracts import user_type_name
    from karu.auth.via import principal_id

    return identity_key(user_type_name(user), principal_id(user))


def identity_key(type_name: str, user_id: int | str) -> str:
    """Like ``user_key()``, for a user that isn't loaded."""
    return hashlib.sha256(encode_json([type_name, str(user_id)])).hexdigest()[:32]


def current_user_key() -> str:
    """Name the signed-in user as ``user_key()`` does; ``""`` for a guest."""
    from karu.auth.via import user

    current = user()
    try:
        return "" if current is None else user_key(current)
    except TypeError:  # a principal without an id: nothing can tell it from another
        return ""


def current_access() -> Access | None:
    """Return the access of the active request or socket, checked no earlier than it began."""
    unit = current_unit()
    if unit is None:
        return None
    return Access(current_user_key(), unit.started_at.timestamp())


class EndedAccess:
    """Remembers whose access ended in the last ``ACCESS_LIFETIME`` seconds."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else SystemClock().now
        self._unknown_before = 0.0
        self._ended: dict[tuple[str, str | None], float] = {}  # oldest first

    def now(self) -> float:
        return self._clock().timestamp()

    def add(self, user: str, channel: str | None) -> None:
        now = self.now()
        for key, ended_at in list(self._ended.items()):
            if now - ended_at <= ACCESS_LIFETIME:
                break
            del self._ended[key]
        self._ended.pop((user, channel), None)
        self._ended[(user, channel)] = now

    def reset(self) -> None:
        """Trust no earlier check: this node may have missed the end of any access until now."""
        self._unknown_before = self.now()

    def covers(self, access: Access, channel: str | None = None) -> bool:
        """Return whether ``access`` ended, everywhere or on ``channel``, after its check."""
        if not access.user:
            return False
        if access.checked_at < self._unknown_before:
            return True
        ended = (self._ended.get((access.user, name)) for name in (None, channel))
        return any(at is not None and at > access.checked_at for at in ended)
