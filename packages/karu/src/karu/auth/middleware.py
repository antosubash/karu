"""Authentication and authorization route middleware."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from karu._internal.clock import clock_timestamp
from karu._internal.errors import ForbiddenError, HttpError, UnauthorizedError
from karu._internal.scope import USER_WAS_BOUND_EXTRA, current_unit
from karu.auth.contracts import MustVerifyEmail
from karu.auth.via import apply_pending_auth_cookies, user
from karu.i18n._translate import tr
from karu.middleware.base import Next
from karu.session.session import Session
from karu.web.redirect import redirect, same_origin_referer
from karu.web.request import Request
from karu.web.response import Response

__all__ = [
    "DEFAULT_PASSWORD_CONFIRMATION_LIFETIME",
    "PASSWORD_CONFIRMED_AT_KEY",
    "PASSWORD_CONFIRM_ROUTE",
    "Authenticate",
    "RedirectIfAuthenticated",
    "RequirePassword",
    "RequireVerifiedEmail",
    "confirm_password",
    "password_confirmed_recently",
]

PASSWORD_CONFIRMED_AT_KEY = "auth.password_confirmed_at"  # noqa: S105
PASSWORD_CONFIRM_ROUTE = "password.confirm"  # noqa: S105
DEFAULT_PASSWORD_CONFIRMATION_LIFETIME = 3 * 3600.0  # 3 hours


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


def _within_seconds(within: float | timedelta) -> float:
    seconds = within.total_seconds() if isinstance(within, timedelta) else float(within)
    return seconds if seconds > 0 else DEFAULT_PASSWORD_CONFIRMATION_LIFETIME


def password_confirmed_recently(
    request: Request,
    *,
    within: float | timedelta = DEFAULT_PASSWORD_CONFIRMATION_LIFETIME,
) -> bool:
    """Return True if the session recorded a password confirmation within ``within`` seconds."""
    sess = request.session
    if sess is None:
        return False
    confirmed_at = sess.get(PASSWORD_CONFIRMED_AT_KEY)
    if not isinstance(confirmed_at, (int, float)) or isinstance(confirmed_at, bool):
        return False
    age = clock_timestamp() - float(confirmed_at)
    return 0.0 <= age < _within_seconds(within)


async def confirm_password(request: Request, password: str, *, guard: Any = None) -> bool:
    """Verify the authenticated user's password and stamp ``auth.password_confirmed_at``."""
    sess = request.session
    if sess is None:
        raise RuntimeError("confirm_password() requires StartSession middleware.")
    resolved = guard
    if resolved is None:
        if request.app is None or getattr(request.app, "users", None) is None:
            raise RuntimeError(
                "confirm_password() requires Options(users=...) or an explicit SessionGuard."
            )
        resolved = request.app.session_guard
    current = await _authenticated_user(guard, request)
    if current is None:
        raise UnauthorizedError("Authentication required.")
    stored = await resolved._load_current(current)
    if not await resolved.check_password(stored, password):
        return False
    sess.put(PASSWORD_CONFIRMED_AT_KEY, clock_timestamp())
    return True


class RequirePassword:
    """Require a recent password confirmation before accessing a sensitive route.

    Guests fail with 401. Users without a recent confirmation redirect to the route named
    ``password.confirm`` (or ``redirect_to``), while JSON requests or apps without that route
    receive HTTP 423 Locked.
    """

    def __init__(
        self,
        *,
        within: float | timedelta = DEFAULT_PASSWORD_CONFIRMATION_LIFETIME,
        redirect_to: str | Callable[[], str] | None = None,
        guard: Any = None,
    ) -> None:
        self._within = _within_seconds(within)
        self._redirect_to = redirect_to
        self._guard = guard

    async def handle(self, request: Request, next: Next) -> Response:
        if await _authenticated_user(self._guard, request) is None:
            raise UnauthorizedError()
        sess = request.session
        if sess is None:
            raise RuntimeError("RequirePassword requires StartSession middleware on this route.")
        if password_confirmed_recently(request, within=self._within):
            return await next(request)

        target: str | None = None
        if self._redirect_to is not None:
            target = (
                self._redirect_to if isinstance(self._redirect_to, str) else self._redirect_to()
            )
        elif request.app is not None and request.app.urls.has(PASSWORD_CONFIRM_ROUTE):
            target = request.app.url_for(PASSWORD_CONFIRM_ROUTE)

        if request.expects_json() or target is None:
            raise HttpError(
                "Password confirmation required.",
                status_code=423,
                reason="password-confirmation-required",
            )

        if request.method in ("GET", "HEAD"):
            sess.put("url.intended", request.full_url)
        elif (referer := same_origin_referer(request)) is not None:
            sess.put("url.intended", referer)
        else:
            sess.forget("url.intended")

        request.set_reason("password-confirmation-required")
        return redirect(target)
