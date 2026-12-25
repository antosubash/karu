"""Who is signed in, and whether they may use the panel."""

from __future__ import annotations

from karu import services_of
from karu.auth import Authenticatable, authorize, set_current_user
from karu.middleware import Next
from karu.view import share, view
from karu.web import ForbiddenError, Request, Response, redirect

from karu_admin.pages import frame
from karu_admin.settings import Settings
from karu_admin.setup import setup_state
from karu_admin.urls import address


async def signed_in_user(request: Request) -> Authenticatable | None:
    """Return the user of the session, from the app's ``Options(users=...)``.

    Anyone else is dropped: the app's own middleware may know users of another kind.
    """
    current = await request.app.session_guard.authenticate_request(request)
    if current is None:
        set_current_user(None)
    return current


class ApplyAdminBrand:
    """Share the panel's resolved ``Brand`` and theme stylesheet URL with admin templates."""

    async def handle(self, request: Request, next: Next) -> Response:
        settings = services_of(Settings)
        share("admin_brand", settings.effective_brand(request.app.brand))
        share("admin_theme_stylesheet", settings.stylesheet_url(request.app.theme_stylesheet.url))
        return await next(request)


class CheckSetupReadiness:
    """Short-circuit setup entry routes before session/cookies when prerequisites are missing."""

    def __init__(self, path: str) -> None:
        base = "/" + path.strip("/") if path.strip("/") else ""
        self._roots = frozenset({base or "/", f"{base}/"})
        self._login = f"{base}/login"
        self._setup = f"{base}/setup"

    async def handle(self, request: Request, next: Next) -> Response:
        if not services_of(Settings).uses_default_access:
            return await next(request)
        req_path = request.path
        if req_path not in self._roots and req_path not in (self._login, self._setup):
            return await next(request)
        if request.method not in ("GET", "HEAD") and not (
            request.method == "POST" and req_path == self._setup
        ):
            return await next(request)
        state, ready = await setup_state(request.app)
        if state != "not_ready":
            return await next(request)
        if req_path in self._roots:
            return redirect(address("login"))
        if req_path == self._login:
            return redirect(address("setup"))
        if request.method == "POST":
            raise ForbiddenError()
        return view("admin::setup/not_ready", {"ready": ready})


class RequireAccess:
    """Ask ``AdminPackage(can_enter=...)`` on every request, and answer with a 403 otherwise."""

    async def handle(self, request: Request, next: Next) -> Response:
        await authorize(services_of(Settings).can_enter)
        return await next(request)


class RequireOperator:
    """Ask ``AdminPackage(can_operate=...)``, for the pages about the running app."""

    async def handle(self, request: Request, next: Next) -> Response:
        await authorize(services_of(Settings).can_operate)
        return await next(request)


class RequireViewer:
    """Ask ``AdminPages(can_view=...)``, and share what the layout needs with their templates.

    So a template also has the menu when it is rendered without ``karu_admin.page()``.
    """

    def __init__(self, name: str) -> None:
        self._name = name

    async def handle(self, request: Request, next: Next) -> Response:
        await authorize(services_of(Settings).pages[self._name].can_view)
        for key, value in (await frame()).items():
            share(key, value)
        share("admin_here", self._name)
        return await next(request)
