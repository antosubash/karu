"""Resolve the session user for a WebSocket handshake through the route's HTTP middleware."""

from __future__ import annotations

import logging
from typing import Any

from karu._internal.errors import HttpError
from karu._internal.scope import current_unit

__all__ = ["WS_MIDDLEWARE_SCOPE_KEY", "authenticate_websocket", "resolve_session_user"]

WS_MIDDLEWARE_SCOPE_KEY = "karu.ws_middleware"
_logger = logging.getLogger("karu.reverb")


async def _empty_receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


def _handshake_request(ws: Any) -> Any:
    from karu.web.body import BoundedReceive
    from karu.web.request import Request

    scope = dict(ws.scope)
    scope.update(type="http", method="GET", scheme="https" if ws.is_secure else "http")
    bounded = BoundedReceive(_empty_receive, max_bytes=0, content_length=0)
    return Request(
        scope,
        bounded,
        headers=ws.headers,
        ip=getattr(ws, "ip", ""),
        is_secure=bool(getattr(ws, "is_secure", False)),
        host=getattr(ws, "host", ""),
        app=ws.app,
        path=str(scope.get("path", "/")),
    )


async def resolve_session_user(r: Any) -> Any | None:
    """Return ``auth.user()``, else bind the session's user via the App ``users`` provider."""
    from karu.auth.guard import SessionGuard
    from karu.auth.via import user

    found = user()
    users = getattr(getattr(r, "app", None), "users", None)
    if found is None and users is not None and current_unit() is not None:
        found = await SessionGuard(users).authenticate_request(r)
    return found


async def authenticate_websocket(ws: Any) -> Any | None:
    """Run the WebSocket route's web/route middleware as a GET and bind the session user.

    Cookie decryption, ``StartSession`` and any auth middleware on the route run exactly as for
    an HTTP request, so ``karu.auth.user()`` works inside the socket handler and channel
    authorizers afterwards. When no auth middleware bound a user but the session carries one,
    the App's ``users`` provider resolves it. Returns the user, or None for guests.
    """
    from karu.auth.via import set_current_user
    from karu.middleware.base import compose
    from karu.web.response import no_content

    stack = tuple(ws.scope.get(WS_MIDDLEWARE_SCOPE_KEY, ()))
    req = _handshake_request(ws)
    resolved: dict[str, Any] = {}

    async def _terminal(r: Any) -> Any:
        resolved["user"] = await resolve_session_user(r)
        return no_content()

    unit = current_unit()
    previous_request = unit.request if unit is not None else None
    if unit is not None:
        unit.request = req
    try:
        await compose(stack, _terminal)(req)
    except HttpError as exc:
        _logger.debug("websocket handshake middleware rejected the guest: %s", exc)
    finally:
        if unit is not None:
            unit.request = previous_request
        await req.close()
    found = resolved.get("user")
    if unit is not None:
        set_current_user(found)
    return found
