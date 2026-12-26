"""Authentication and authorization middleware for ``karu-content``."""

from __future__ import annotations

from karu import services_of
from karu.auth import Authenticatable, authorize, set_current_user
from karu.middleware import Next, ValidateSignature
from karu.web import InvalidSignatureError, Request, Response

from karu_content.newsletter_pages import dead_link
from karu_content.settings import Settings


async def signed_in_user(request: Request) -> Authenticatable | None:
    """Return the signed-in user from the app's ``Options(users=...)``, or ``None``."""
    if request.app.users is None:
        set_current_user(None)
        return None
    current = await request.app.session_guard.authenticate_request(request)
    if current is None:
        set_current_user(None)
    return current


class RequireContentAccess:
    """Ask ``ContentPackage(can_edit=...)`` on every studio request, answering 403 otherwise."""

    async def handle(self, request: Request, next: Next) -> Response:
        await authorize(services_of(Settings).can_edit)
        return await next(request)


class SignedNewsletterLink:
    """``ValidateSignature``, with a page a reader understands for a link that fails it."""

    async def handle(self, request: Request, next: Next) -> Response:
        try:
            return await ValidateSignature().handle(request, next)
        except InvalidSignatureError:
            return await dead_link(request)
