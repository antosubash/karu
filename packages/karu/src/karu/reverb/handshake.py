"""Resolve the session user for a WebSocket handshake through the route's HTTP middleware."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from karu._internal.errors import HttpError
from karu._internal.scope import current_unit

__all__ = [
    "WS_MIDDLEWARE_SCOPE_KEY",
    "WS_ROUTE_SCOPE_KEY",
    "WS_UNIT_KEY",
    "HandshakeRejectedError",
    "HandshakeResult",
    "authenticate_websocket",
    "current_user_id",
    "resolve_session_user",
    "run_websocket_handshake",
]

WS_MIDDLEWARE_SCOPE_KEY = "karu.ws_middleware"
WS_ROUTE_SCOPE_KEY = "karu.ws_route"
WS_UNIT_KEY = "karu.ws_unit"  # set on the unit of work of a socket
_logger = logging.getLogger("karu.reverb")


class HandshakeRejectedError(HttpError):
    """Raised when route middleware rejects a WebSocket handshake."""

    status_code = 403
    default_detail = "WebSocket handshake rejected."


@dataclass(frozen=True, slots=True)
class HandshakeResult:
    """Outcome of running the WebSocket route's HTTP middleware stack."""

    allowed: bool
    user: Any | None = None
    reason: str = ""


async def _empty_receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


def _handshake_request(ws: Any) -> Any:
    from karu.web.body import BoundedReceive
    from karu.web.request import Request

    scope = dict(ws.scope)
    scope.update(type="http", method="GET", scheme="https" if ws.is_secure else "http")
    bounded = BoundedReceive(_empty_receive, max_bytes=0, content_length=0)
    request = Request(
        scope,
        bounded,
        headers=ws.headers,
        ip=ws.ip,
        is_secure=ws.is_secure,
        host=ws.host,
        app=ws.app,
        path=str(scope.get("path", "/")),
    )
    if (route := scope.get(WS_ROUTE_SCOPE_KEY)) is not None:
        request.set_route_info(
            name=route.name,
            pattern=route.pattern.raw,
            domain=route.domain,
            path_params=ws.path_params,
        )
    return request


def current_user_id() -> object:
    """Return ``auth.id()``: the fallback member id for presence channels."""
    from karu.auth.via import id as auth_id

    return auth_id()


async def resolve_session_user(request: Any) -> Any | None:
    """Return ``auth.user()``, else bind the session's user via the App ``users`` provider."""
    from karu.auth.guard import SessionGuard
    from karu.auth.via import ACT_AS_TOKEN_SCOPE_KEY, ACT_AS_USER_SCOPE_KEY, user

    found = user()
    users = getattr(getattr(request, "app", None), "users", None)
    by_session = False
    if found is None and users is not None and current_unit() is not None:
        found = await SessionGuard(users).authenticate_request(request)
        by_session = (
            request.scope.get(ACT_AS_TOKEN_SCOPE_KEY) is None and request.session is not None
        )
    if found is None and not by_session:
        found = request.scope.get(ACT_AS_USER_SCOPE_KEY)
    return found


async def run_websocket_handshake(ws: Any) -> HandshakeResult:
    """Run the WebSocket route's HTTP middleware and report whether the upgrade is allowed."""
    from karu.auth.via import set_current_user
    from karu.middleware.base import compose
    from karu.web.response import no_content

    unit = current_unit()
    stack = tuple(ws.scope.get(WS_MIDDLEWARE_SCOPE_KEY, ()))
    req = _handshake_request(ws)
    resolved: dict[str, Any] = {}
    terminal_ran = False

    async def _terminal(request: Any) -> Any:
        nonlocal terminal_ran
        terminal_ran = True
        resolved["user"] = await resolve_session_user(request)
        return no_content()

    previous_request = unit.request if unit is not None else None
    if unit is not None:
        unit.request = req
    try:
        resp = await compose(stack, _terminal)(req)
    except HttpError as exc:
        _logger.debug("websocket handshake middleware rejected connection: %s", exc)
        return HandshakeResult(allowed=False, reason=str(exc) or f"http-{exc.status_code}")
    finally:
        if unit is not None:
            unit.request = previous_request
        await req.close()

    status = getattr(resp, "status", 200)
    if not terminal_ran or not (200 <= status < 300):
        _logger.debug(
            "websocket handshake middleware short-circuited with status %s (terminal_ran=%s)",
            status,
            terminal_ran,
        )
        return HandshakeResult(allowed=False, reason=f"middleware-status-{status}")

    found = resolved.get("user")
    if unit is not None:
        set_current_user(found)
    return HandshakeResult(allowed=True, user=found)


async def authenticate_websocket(ws: Any) -> Any | None:
    """Run the WebSocket route's web/route middleware as a GET and bind the session user.

    Cookie decryption, ``StartSession`` and any auth middleware on the route run exactly as for
    an HTTP request, so ``karu.auth.user()`` works inside the socket handler and channel
    authorizers afterwards. When no auth middleware bound a user but the session carries one,
    the App's ``users`` provider resolves it. Returns the user, or None for guests. Raises
    :class:`HandshakeRejectedError` if route middleware rejects or redirects the handshake.
    """
    result = await run_websocket_handshake(ws)
    if not result.allowed:
        raise HandshakeRejectedError(result.reason or "WebSocket handshake rejected.")
    return result.user
