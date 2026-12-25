"""Authentication and authorization route middleware."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu._internal.errors import ForbiddenError, UnauthorizedError
from karu._internal.scope import USER_WAS_BOUND_EXTRA, current_unit
from karu.auth.contracts import MustVerifyEmail
from karu.auth.via import apply_pending_auth_cookies, user
from karu.i18n._translate import tr
from karu.middleware.base import Next
from karu.session.session import Session
from karu.web.redirect import redirect, same_origin_referer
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


def _remember_where(request: Request, session: Session) -> None:
    """Have the login lead back to this page, and tell the sender of a form why it is there."""
    if request.method in ("GET", "HEAD"):
        page = request.full_url
        # Inertia sends an expired form back to its page, where the login turns out to be gone.
        # After a deployment the browser loads that page in full, so this isn't an Inertia visit.
        form_was_sent = any("_csrf" in bag for bag in session.error_bags().values())
        from_inertia = form_was_sent
    else:
        page = same_origin_referer(request)  # the page with the form
        form_was_sent = True
        from_inertia = request.is_inertia
    if page is not None:
        session.put("url.intended", page)
    if form_was_sent:
        message = tr("Please log in to continue.")
        if from_inertia:
            request.app.inertia.flash("error", message, request=request)
        else:
            session.flash("error", message)


class Authenticate:
    """Require an authenticated user, redirecting browsers and returning 401 for JSON APIs.

    ``redirect_to`` is an address, or a function that returns one for each request. A package that
    doesn't know where the app puts its routes can return ``route_path("billing.login")``.

    After the login, ``redirect_intended()`` leads back. A guest who sent a form, for example
    because the login ended meanwhile, gets a message in the flashed ``error``.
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
            if request.session is not None:
                _remember_where(request, request.session)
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
