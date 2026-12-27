"""Web middleware for {{app_name}}."""

from __future__ import annotations

from typing import Any

from karu import inertia
from karu.auth import user as auth_user
from karu.brand import theme_mode
from karu.middleware import Next
from karu.web import Request, Response

from app.models import User


def _auth_props() -> dict[str, Any]:
    # Evaluated lazily when a page renders, so routes behind Authenticate() see the user.
    me = auth_user(User)
    return {"user": None if me is None else {"id": me.id, "name": me.name, "email": me.email}}


class ShareInertiaProps:
    """Share props every Inertia page receives."""

    async def handle(self, request: Request, next: Next) -> Response:
        if auth_user() is None and request.app is not None and request.app.users is not None:
            await request.app.session_guard.authenticate_request(request)
        inertia.share_request("auth", _auth_props)
        if request.app is not None:
            brand = request.app.brand
            scheme = brand.tokens.color_scheme
            mode = theme_mode() or (scheme if scheme != "light dark" else "")
            inertia.share_request("brand", brand.public_dict() | {"mode": mode})
            # The zone that forms are read in, so that pages show times in it too.
            inertia.share_request("app_timezone", request.app.config.app.timezone)
        return await next(request)
