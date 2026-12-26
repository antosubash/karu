"""What the pages need before their handlers run."""

from __future__ import annotations

from karu import inertia, require_app
from karu.middleware import Next
from karu.web import Request, Response

__all__ = ["LoadInFull", "login_address"]


class LoadInFull:
    """Have a React app load one of these pages in full, because it can't show it in its own.

    Its login follows a redirect to the page that someone came from, and a link can lead here too.
    """

    async def handle(self, request: Request, next: Next) -> Response:
        if request.is_inertia and request.method in ("GET", "HEAD"):
            request.session.reflash()  # the message is for the page that loads next
            return inertia.location(request.full_url, request=request)
        return await next(request)


def login_address() -> str:
    """Return the app's route with the name ``login``, or else ``/login``."""
    urls = require_app("karu_teams").urls
    return urls.route_path("login") if urls.has("login") else "/login"
