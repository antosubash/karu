"""Authentication and authorization route middleware."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu._internal.errors import ForbiddenError, UnauthorizedError
from karu._internal.scope import USER_WAS_BOUND_EXTRA, current_unit
from karu.auth.contracts import MustVerifyEmail
from karu.auth.via import apply_pending_auth_cookies, user
from karu.middleware.base import Next
from karu.web.redirect import redirect
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["Authenticate", "RedirectIfAuthenticated", "RequireVerifiedEmail"]


def _redirect_to(address: str | Callable[[], str]) -> Response:
    return redirect(address if isinstance(address, str) else address())


async def _authenticated_user(guard: Any, request: Request) -> Any | None:
    """Return the user ``guard`` accepts, or by default the bound user or ``Options.users``'s.

    An explicit guard always decides itself: the user already bound to the request may come from
    another guard, with another type of user.
    """
    if guard is not None:
        current = await guard.authenticate_request(request)
    else:
        current = user()
        if current is None and getattr(request.app, "users", None) is not None:
            current = await request.app.session_guard.authenticate_request(request)
    if current is not None and (unit := current_unit()) is not None:
        unit.set_extra(USER_WAS_BOUND_EXTRA, True)  # the answer is for them, bound or not
    return current


class Authenticate:
    """Require an authenticated user, redirecting browsers and returning 401 for JSON APIs.

    ``redirect_to`` is an address, or a function that returns one for each request. A package that
    doesn't know where the app puts its routes can return ``route_path("billing.login")``.
    """

    def __init__(
        self, guard: Any = None, *, redirect_to: str | Callable[[], str] = "/login"
    ) -> None:
        self._guard = guard
        self._redirect_to = redirect_to

    async def handle(self, request: Request, next: Next) -> Response:
        if await _authenticated_user(self._guard, request) is None:
            if request.expects_json():
                raise UnauthorizedError()
            request.set_reason("unauthenticated")
            if request.method in ("GET", "HEAD") and request.session is not None:
                request.session.put("url.intended", request.full_url)
            return _redirect_to(self._redirect_to)
        resp = await next(request)
        return apply_pending_auth_cookies(resp)


class RedirectIfAuthenticated:
    """Redirect already-authenticated users away from guest-only pages (e.g. login)."""

    def __init__(self, guard: Any = None, *, redirect_to: str | Callable[[], str] = "/") -> None:
        self._guard = guard
        self._redirect_to = redirect_to

    async def handle(self, request: Request, next: Next) -> Response:
        if await _authenticated_user(self._guard, request) is not None:
            return _redirect_to(self._redirect_to)
        resp = await next(request)
        return apply_pending_auth_cookies(resp)


class RequireVerifiedEmail:
    """Reject authenticated users whose email has not been verified."""

    def __init__(self, *, redirect_to: str | Callable[[], str] = "/verify-email") -> None:
        self._redirect_to = redirect_to

    async def handle(self, request: Request, next: Next) -> Response:
        current = user()
        if current is None:
            raise UnauthorizedError()
        if not isinstance(current, MustVerifyEmail) or not current.has_verified_email():
            if request.expects_json():
                raise ForbiddenError("Email address is not verified.")
            request.set_reason("email-unverified")
            return _redirect_to(self._redirect_to)
        return await next(request)
