"""Who is signed in, and whether they may use the panel."""

from __future__ import annotations

from karu import services_of
from karu.auth import Authenticatable, authorize, set_current_user
from karu.middleware import Next
from karu.view import share
from karu.web import Request, Response

from karu_admin.settings import Settings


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
