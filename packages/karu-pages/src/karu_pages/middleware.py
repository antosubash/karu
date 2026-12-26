"""Authentication and authorization middleware for the visual page builder."""

from __future__ import annotations

from karu import services_of
from karu.auth import Authenticatable, authorize, set_current_user
from karu.middleware import Next
from karu.view import share
from karu.web import Request, Response

from karu_pages.settings import Settings
from karu_pages.urls import studio_path


async def signed_in_user(request: Request) -> Authenticatable | None:
    """Return the signed-in user from the app's ``Options(users=...)``, or ``None``."""
    if request.app.users is None:
        set_current_user(None)
        return None
    current = await request.app.session_guard.authenticate_request(request)
    if current is None:
        set_current_user(None)
    return current


class RequireEditorAccess:
    """Ask ``PagesPackage(can_edit=...)`` on every builder request, answering 403 otherwise."""

    async def handle(self, request: Request, next: Next) -> Response:
        await authorize(services_of(Settings).can_edit)
        share("studio_path", studio_path(request))
        return await next(request)
