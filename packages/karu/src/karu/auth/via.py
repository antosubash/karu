"""Per-scope auth state accessors and composable ViaGuard authentication middleware."""

from __future__ import annotations

import contextlib
import inspect
import logging
from collections.abc import Awaitable, Callable, Generator, Sequence
from typing import Any, overload

from karu._internal.errors import ScopeError, UnauthorizedError
from karu._internal.scope import current_unit
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

type AuthResolver = Callable[[Request], Awaitable[Any] | Any]

AUTH_USER_SCOPE_KEY = "karu_auth_user"
AUTH_VIA_REMEMBER_SCOPE_KEY = "karu_auth_via_remember"
AUTH_PENDING_COOKIES_KEY = "karu_auth_pending_cookies"
_logger = logging.getLogger("karu.auth")

__all__ = [
    "AUTH_PENDING_COOKIES_KEY",
    "AUTH_USER_SCOPE_KEY",
    "AUTH_VIA_REMEMBER_SCOPE_KEY",
    "ViaGuard",
    "apply_pending_auth_cookies",
    "check",
    "id",
    "queue_auth_cookie",
    "set_current_user",
    "user",
    "via",
    "via_remember",
    "with_user",
]


@overload
def user(cls: None = None) -> Any | None: ...


@overload
def user[U](cls: type[U]) -> U | None: ...


def user[U](cls: type[U] | None = None) -> U | Any | None:
    """Return the authenticated user bound to the active UnitScope, if any."""
    unit = current_unit()
    if unit is None:
        return None
    current = unit.get_extra(AUTH_USER_SCOPE_KEY)
    if current is None:
        return None
    if cls is not None and not isinstance(current, cls):
        raise TypeError(
            f"Expected authenticated user of type {cls.__name__}, got {type(current).__name__}."
        )
    return current


def check() -> bool:
    """Return True if a user is authenticated in the active UnitScope."""
    return user() is not None


def id() -> int | str | None:
    """Return the bound user's ``auth_id()`` (else its ``id`` attribute), or None for guests.

    Any principal works (a ``via()`` token owner, a ``set_current_user()`` guest), not only full
    ``Authenticatable`` users. A bound principal with neither raises ``TypeError`` rather than
    returning None, so per-user keys (rate limits, caches) never collapse into one bucket.
    """
    current = user()
    if current is None:
        return None
    getter = getattr(current, "auth_id", None)
    if callable(getter):
        return getter()
    ident = getattr(current, "id", None)
    if isinstance(ident, int | str) and not isinstance(ident, bool):
        return ident
    raise TypeError(
        f"auth.id(): the bound user {type(current).__name__} has no auth_id() method or "
        "int/str `id` attribute; add `def auth_id(self) -> int | str`."
    )


def via_remember() -> bool:
    """Return True if the active request was authenticated using a remember-me cookie."""
    unit = current_unit()
    if unit is None:
        return False
    return bool(unit.get_extra(AUTH_VIA_REMEMBER_SCOPE_KEY))


def set_current_user(u: Any | None, *, remember: bool | None = None) -> None:
    """Bind (or clear) the authenticated user on the active UnitScope."""
    unit = current_unit()
    if unit is None:
        raise ScopeError(
            "Cannot bind authenticated user without an active UnitScope; wrap the call in "
            "`async with app.scope(): ...` (or `client.scope()` in tests)."
        )
    unit.set_extra(AUTH_USER_SCOPE_KEY, u)
    if u is None:
        unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, False)
    elif remember is not None:
        unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, remember)


def queue_auth_cookie(cookie: Any) -> None:
    """Queue an auth Set-Cookie on the active UnitScope for middleware to attach."""
    unit = current_unit()
    if unit is None:
        return
    existing = unit.get_extra(AUTH_PENDING_COOKIES_KEY)
    cookies = list(existing) if isinstance(existing, list) else []
    cookies.append(cookie)
    unit.set_extra(AUTH_PENDING_COOKIES_KEY, cookies)


def apply_pending_auth_cookies(resp: Response) -> Response:
    """Drain and attach any queued auth cookies from the active UnitScope onto resp."""
    unit = current_unit()
    if unit is None:
        return resp
    pending = unit.get_extra(AUTH_PENDING_COOKIES_KEY)
    if not isinstance(pending, list) or not pending:
        return resp
    unit.set_extra(AUTH_PENDING_COOKIES_KEY, [])
    updated = resp
    for cookie in pending:
        updated = updated.with_cookie(cookie)
    return updated


@contextlib.contextmanager
def with_user(u: Any | None, *, remember: bool = False) -> Generator[None]:
    """Temporarily bind an authenticated user on the active UnitScope."""
    unit = current_unit()
    if unit is None:
        raise ScopeError(
            "with_user() requires an active UnitScope; wrap the call in "
            "`async with app.scope(): ...` (or `client.scope()` in tests)."
        )
    prev_user = unit.get_extra(AUTH_USER_SCOPE_KEY)
    prev_remember = bool(unit.get_extra(AUTH_VIA_REMEMBER_SCOPE_KEY))
    unit.set_extra(AUTH_USER_SCOPE_KEY, u)
    unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, remember if u is not None else False)
    try:
        yield
    finally:
        unit.set_extra(AUTH_USER_SCOPE_KEY, prev_user)
        unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, prev_remember)


class ViaGuard:
    """Composable authentication middleware supporting resolver chains and optional mode."""

    def __init__(
        self,
        resolvers: tuple[AuthResolver, ...],
        *,
        is_optional: bool = False,
    ) -> None:
        if callable(resolvers):
            raise TypeError(
                "ViaGuard expects a sequence of resolvers, not a single callable. "
                "Use via(fn), via(fn).or_session(guard), or via(fn).optional() instead."
            )
        if isinstance(resolvers, (str, bytes)) or not isinstance(resolvers, Sequence):
            raise TypeError(
                "ViaGuard expects a sequence of callable resolvers "
                "(use via(fn), via(fn).or_session(guard), or via(fn).optional())."
            )
        resolver_tuple = tuple(resolvers)
        if not resolver_tuple or not all(callable(r) for r in resolver_tuple):
            raise TypeError(
                "ViaGuard requires at least one callable resolver "
                "(use via(fn), via(fn).or_session(guard), or via(fn).optional())."
            )
        self._resolvers = resolver_tuple
        self._optional = is_optional

    def or_(self, resolver: AuthResolver) -> ViaGuard:
        """Return a new ViaGuard that falls back to resolver when earlier ones return None."""
        return ViaGuard((*self._resolvers, resolver), is_optional=self._optional)

    def or_session(self, guard: Any) -> ViaGuard:
        """Return a new ViaGuard that falls back to a SessionGuard's authenticate_request."""

        async def _session_fallback(r: Request) -> Any:
            if r.session is None:
                _logger.warning(
                    "ViaGuard.or_session() fell back to session auth, but r.session is None; "
                    "add EncryptCookies() and StartSession() to this route or stack."
                )
            result = guard.authenticate_request(r)
            return await result if inspect.isawaitable(result) else result

        return self.or_(_session_fallback)

    def optional(self) -> ViaGuard:
        """Return a new ViaGuard that allows unauthenticated requests to proceed."""
        return ViaGuard(self._resolvers, is_optional=True)

    async def handle(self, r: Request, next: Next) -> Response:
        resolved = None
        for resolver in self._resolvers:
            candidate = resolver(r)
            if inspect.isawaitable(candidate):
                candidate = await candidate
            if candidate is not None:
                resolved = candidate
                break
        if resolved is not None:
            set_current_user(resolved)
        elif not self._optional:
            raise UnauthorizedError()
        resp = await next(r)
        return apply_pending_auth_cookies(resp)


def via(resolver: AuthResolver) -> ViaGuard:
    """Create a composable authentication middleware from a request->user callable."""
    return ViaGuard((resolver,))
