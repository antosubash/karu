"""Per-scope auth state accessors and composable ViaGuard authentication middleware."""

from __future__ import annotations

import contextlib
import inspect
import logging
from collections.abc import Awaitable, Callable, Generator, Sequence
from typing import Any, overload

from karu._internal.auth_cookies import (
    AUTH_PENDING_COOKIES_KEY,
    apply_pending_auth_cookies,
    queue_auth_cookie,
)
from karu._internal.errors import ForbiddenError, ScopeError, UnauthorizedError
from karu._internal.scope import USER_WAS_BOUND_EXTRA, UnitScope, current_unit
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

type AuthResolver = Callable[[Request], Awaitable[Any] | Any]

AUTH_USER_SCOPE_KEY = "karu_auth_user"
AUTH_VIA_REMEMBER_SCOPE_KEY = "karu_auth_via_remember"
AUTH_TOKEN_SCOPE_KEY = "karu_auth_token"  # noqa: S105 - the name of a key
# Set in the ASGI scope by ``TestClient.acting_as()`` only; no server or request can set them.
ACT_AS_USER_SCOPE_KEY = "karu.act_as_user"
ACT_AS_TOKEN_SCOPE_KEY = "karu.act_as_token"  # noqa: S105 - the name of a key
_logger = logging.getLogger("karu.auth")

__all__ = [
    "AUTH_PENDING_COOKIES_KEY",
    "AUTH_USER_SCOPE_KEY",
    "AUTH_VIA_REMEMBER_SCOPE_KEY",
    "ViaGuard",
    "apply_pending_auth_cookies",
    "check",
    "id",
    "principal_id",
    "queue_auth_cookie",
    "require_user",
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


@overload
def require_user(cls: None = None) -> Any: ...


@overload
def require_user[U](cls: type[U]) -> U: ...


def require_user[U](cls: type[U] | None = None) -> U | Any:
    """Like ``user()``, but raise ``UnauthorizedError`` (HTTP 401) when nobody is signed in.

    Raises ``ForbiddenError`` (HTTP 403) when the request is authenticated with a program
    ``ApiToken`` (no associated user) and a specific user class is requested.
    """
    current = user()
    if current is None:
        raise UnauthorizedError()
    if cls is not None and not isinstance(current, cls):
        from karu.auth.token_scopes import ApiToken

        if isinstance(current, ApiToken):
            raise ForbiddenError("This endpoint requires a user, not a program API token.")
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
    return None if current is None else principal_id(current)


def principal_id(principal: Any) -> int | str:
    """Return ``principal.auth_id()``, else its ``id`` attribute."""
    getter = getattr(principal, "auth_id", None)
    if callable(getter):
        return getter()
    ident = getattr(principal, "id", None)
    if isinstance(ident, int | str) and not isinstance(ident, bool):
        return ident
    raise TypeError(
        f"auth.id(): the bound user {type(principal).__name__} has no auth_id() method or "
        "int/str `id` attribute; add `def auth_id(self) -> int | str`."
    )


def via_remember() -> bool:
    """Return True if the active request was authenticated using a remember-me cookie."""
    unit = current_unit()
    if unit is None:
        return False
    return bool(unit.get_extra(AUTH_VIA_REMEMBER_SCOPE_KEY))


def _bind(unit: UnitScope, u: Any | None) -> None:
    unit.set_extra(AUTH_USER_SCOPE_KEY, u)
    if u is not None:
        unit.set_extra(USER_WAS_BOUND_EXTRA, True)


def set_current_user(u: Any | None, *, remember: bool | None = None) -> None:
    """Bind (or clear) the authenticated user on the active UnitScope."""
    unit = current_unit()
    if unit is None:
        raise ScopeError(
            "Cannot bind authenticated user without an active UnitScope; wrap the call in "
            "`async with app.scope(): ...` (or `client.scope()` in tests)."
        )
    _bind(unit, u)
    if u is None:
        unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, False)
    elif remember is not None:
        unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, remember)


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
    _bind(unit, u)
    unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, remember if u is not None else False)
    try:
        yield
    finally:
        unit.set_extra(AUTH_USER_SCOPE_KEY, prev_user)
        unit.set_extra(AUTH_VIA_REMEMBER_SCOPE_KEY, prev_remember)


def bearer_challenge(request: Request) -> str:
    """Say how to sign in, and whether a token was sent that nobody accepted (RFC 6750)."""
    return "Bearer" if request.bearer_token() is None else 'Bearer error="invalid_token"'


class ViaGuard:
    """Composable authentication middleware supporting resolver chains and optional mode."""

    def __init__(
        self,
        resolvers: tuple[AuthResolver, ...],
        *,
        is_optional: bool = False,
        accepts_session: bool = False,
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
        self.accepts_session = accepts_session
        """Whether a session login is enough, for the API docs."""

    @property
    def is_optional(self) -> bool:
        """Whether a request without a sign-in is let through."""
        return self._optional

    def uses(self, resolver: AuthResolver) -> bool:
        """Whether ``resolver`` is in the chain."""
        return resolver in self._resolvers

    def or_(self, resolver: AuthResolver) -> ViaGuard:
        """Return a new ViaGuard that falls back to resolver when earlier ones return None."""
        return ViaGuard(
            (*self._resolvers, resolver),
            is_optional=self._optional,
            accepts_session=self.accepts_session,
        )

    def or_session(self, guard: Any) -> ViaGuard:
        """Return a new ViaGuard that falls back to a SessionGuard's authenticate_request."""

        async def _session_fallback(request: Request) -> Any:
            if request.session is None and not request.is_shareable:
                _logger.warning(
                    "ViaGuard.or_session() fell back to session auth, but request.session is None; "
                    "add EncryptCookies() and StartSession() to this route or stack."
                )
            result = guard.authenticate_request(request)
            return await result if inspect.isawaitable(result) else result

        either = self.or_(_session_fallback)
        either.accepts_session = True
        return either

    def optional(self) -> ViaGuard:
        """Return a new ViaGuard that allows unauthenticated requests to proceed."""
        return ViaGuard(self._resolvers, is_optional=True, accepts_session=self.accepts_session)

    async def handle(self, request: Request, next: Next) -> Response:
        resolved = None
        for resolver in self._resolvers:
            candidate = resolver(request)
            if inspect.isawaitable(candidate):
                candidate = await candidate
            if candidate is not None:
                resolved = candidate
                break
        # A session fallback with a session already answered for acting_as(), type check included.
        token = request.scope.get(ACT_AS_TOKEN_SCOPE_KEY)
        by_session = token is None and self.accepts_session and request.session is not None
        if resolved is None and not by_session:
            resolved = request.scope.get(ACT_AS_USER_SCOPE_KEY)
            if token is not None and (unit := current_unit()) is not None:
                unit.set_extra(AUTH_TOKEN_SCOPE_KEY, token)
        if resolved is not None:
            set_current_user(resolved)
        elif not self._optional:
            raise UnauthorizedError(headers={"WWW-Authenticate": bearer_challenge(request)})
        resp = await next(request)
        return apply_pending_auth_cookies(resp)


def via(resolver: AuthResolver) -> ViaGuard:
    """Create a composable authentication middleware from a request->user callable."""
    return ViaGuard((resolver,))
