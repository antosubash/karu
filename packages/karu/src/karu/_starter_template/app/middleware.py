"""Web middleware for {{app_name}}."""

from __future__ import annotations

from typing import Any

from karu import inertia
from karu.auth import user as auth_user
from karu.middleware import Next
from karu.web import Request, Response

from app.models import User


def _auth_props() -> dict[str, Any]:
    # Evaluated lazily when a page renders, so routes behind Authenticate() see the user.
    me = auth_user(User)
    return {"user": None if me is None else {"id": me.id, "name": me.name, "email": me.email}}


class ShareInertiaProps:
    """Share props every Inertia page receives (like Laravel's HandleInertiaRequests)."""

    async def handle(self, r: Request, next: Next) -> Response:
        if auth_user() is None and r.app is not None and r.app.users is not None:
            await r.app.session_guard.authenticate_request(r)
        inertia.share_request("auth", _auth_props)
        return await next(r)
