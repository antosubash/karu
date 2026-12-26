"""Whether the login that a request began with still counts, for work that must not outlive it.

``Authenticate()`` checks a login once, before the handler. A logout or a new password can come
while the request is still being read or answered. What such a request stores for later, like a
device for push notifications, is therefore checked again after it is stored.
"""

from __future__ import annotations

import hashlib
from typing import Any

from karu._internal.scope import current_unit, reading_from_primary
from karu.auth.contracts import Authenticatable, user_type_name
from karu.auth.via import user
from karu.session.session import Session, current_session

__all__ = ["LOGIN_KEY", "login_id", "login_still_counts", "remember_login"]

# Session key: {"type": user type, "proofs": [signature], "id": random}, next to the user id.
LOGIN_KEY = "_login"
_CHECKED_KEY = "karu_auth_checked_login"


def remember_login(guard: Any, u: Authenticatable | None) -> None:
    """For guards: ``u`` is logged in to this request by ``guard``, or with ``None`` nobody is."""
    if (unit := current_unit()) is not None:
        unit.set_extra(_CHECKED_KEY, None if u is None else (guard, u))


def login_id(session: Session | None = None) -> str | None:
    """Name the login of the session, the request's by default, without giving away its cookie.

    It stays the same when the session gets a new id, and a new login gets another one.
    """
    sess = session if session is not None else current_session()
    login = sess.get(LOGIN_KEY) if sess is not None else None
    if sess is None or not isinstance(login, dict):
        return None
    # A session from before logins had an id of their own.
    return hashlib.sha256(str(login.get("id") or sess.id).encode()).hexdigest()


async def login_still_counts() -> bool:
    """Ask the session store and the primary database again who may act in this request.

    Returns ``True`` outside of requests, and where nobody is signed in.
    """
    unit = current_unit()
    if unit is None or unit.request is None:
        return True
    if (checked := unit.get_extra(_CHECKED_KEY)) is not None:
        guard, u = checked
        return await guard.still_holds(unit.request, u)
    # Signed in without a session, for example with a token: only the password can be compared.
    u, users = user(), getattr(unit.app, "users", None)
    if not isinstance(u, Authenticatable) or users is None:
        return True
    with reading_from_primary():
        stored = await users.find_by_id(u.auth_id())
    if not isinstance(stored, Authenticatable) or user_type_name(stored) != user_type_name(u):
        return True  # a user of another provider
    return stored.auth_password() == u.auth_password()
