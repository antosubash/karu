"""Pending auth cookie queue stored on the active UnitScope.

Lives in ``karu._internal`` so ``karu.session.middleware`` can flush cookies
queued by ``karu.auth`` without importing ``karu.auth`` (and its optional
``karu.model`` / ``karu.db`` / ``sqlalchemy`` dependency chain) at import time.
"""

from __future__ import annotations

from typing import Any

from karu._internal.scope import current_unit

AUTH_PENDING_COOKIES_KEY = "karu_auth_pending_cookies"


def queue_auth_cookie(cookie: Any) -> None:
    """Queue an auth Set-Cookie on the active UnitScope for middleware to attach."""
    unit = current_unit()
    if unit is None:
        return
    existing = unit.get_extra(AUTH_PENDING_COOKIES_KEY)
    cookies = list(existing) if isinstance(existing, list) else []
    cookies.append(cookie)
    unit.set_extra(AUTH_PENDING_COOKIES_KEY, cookies)


def apply_pending_auth_cookies[RespT](resp: RespT) -> RespT:
    """Drain and attach any queued auth cookies from the active UnitScope onto resp."""
    unit = current_unit()
    if unit is None:
        return resp
    pending = unit.get_extra(AUTH_PENDING_COOKIES_KEY)
    if not isinstance(pending, list) or not pending:
        return resp
    unit.set_extra(AUTH_PENDING_COOKIES_KEY, [])
    updated: Any = resp
    for cookie in pending:
        updated = updated.with_cookie(cookie)
    return updated
