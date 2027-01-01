"""ASGI WebSocket wrapper and kernel dispatch handler for Karu."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from starlette.websockets import WebSocket as StarletteWebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from karu._internal.routepattern import WEBSOCKET_METHOD, normalize_uri
from karu._internal.scope import enter_unit
from karu._internal.security_log import LogLimit, log_warning
from karu.middleware.security import TrustHosts
from karu.reverb.handshake import (
    WS_MIDDLEWARE_SCOPE_KEY,
    WS_ROUTE_SCOPE_KEY,
    WS_UNIT_KEY,
    HandshakeRejectedError,
)
from karu.web._ws_origin import WS_ORIGIN_REASON, ws_origin_allowed
from karu.web.asgi import has_nul, resolve_proxy_context, resolve_reporter
from karu.web.body import ASGIReceive
from karu.web.form import extract_hostname
from karu.web.reasons import diagnostics_enabled
from karu.web.send import ASGISend

if TYPE_CHECKING:
    from karu.web.kernel import Kernel

__all__ = [
    "KaruWebSocket",
    "WebSocket",
    "WebSocketDisconnect",
    "build_karu_websocket",
    "check_websocket_hosts",
    "check_websocket_origin",
    "handle_websocket",
    "resolve_websocket_proxy_context",
    "run_websocket",
]

#: An origin as a browser writes it. The sender chooses the header, so nothing else is logged.
_ORIGIN = re.compile(r"null|[a-z][a-z0-9+.-]{0,20}://[A-Za-z0-9._:\[\]-]{1,260}")


class KaruWebSocket(StarletteWebSocket):
    """Thin Starlette WebSocket wrapper exposing Karu app, proxy, and path-param helpers."""

    def __init__(
        self,
        scope: dict[str, Any],
        receive: Any,
        send: Any,
        *,
        app: Any = None,
        path_params: dict[str, str] | None = None,
        ip: str = "",
        is_secure: bool = False,
        host: str = "",
    ) -> None:
        params = (
            dict(path_params) if path_params is not None else dict(scope.get("path_params", {}))
        )
        scope["app"] = app
        scope["path_params"] = params
        super().__init__(scope, receive, send)
        self._karu_app = app
        self._karu_path_params = params
        self.ip = ip
        self.is_secure = is_secure
        self.host = host

    @property
    def app(self) -> Any:
        return self._karu_app

    @property
    def path_params(self) -> dict[str, Any]:
        return self._karu_path_params

    def path_value(self, name: str, default: str = "") -> str:
        """Return a captured route path parameter value, or ``default`` if absent."""
        return self._karu_path_params.get(name, default)


WebSocket = KaruWebSocket


async def _close_quietly(
    send: ASGISend,
    closed: bool,
    *,
    code: int = 1000,
) -> None:
    if closed:
        return
    with contextlib.suppress(Exception):
        await send({"type": "websocket.close", "code": code})


def check_websocket_hosts(items: Any, hostname: str, logger: Any) -> bool:
    """Return False when any ``TrustHosts`` middleware in ``items`` rejects ``hostname``."""
    return all(not isinstance(mw, TrustHosts) or mw.admit(hostname, logger) for mw in items)


def resolve_websocket_proxy_context(
    proxies: Any,
    scope: dict[str, Any],
) -> tuple[Any, str, bool, str, str]:
    """Resolve trusted proxy headers and normalized hostname for a WebSocket scope."""
    raw_scheme = str(scope.get("scheme", "ws")).lower()
    http_scheme = "https" if raw_scheme == "wss" else "http"
    headers, ip, is_secure, host = resolve_proxy_context(proxies, scope, scheme=http_scheme)
    hostname = extract_hostname(host.strip()) if host else ""
    return headers, ip, is_secure, host, hostname


async def check_websocket_origin(
    app: Any,
    headers: Any,
    host: str,
    *,
    is_secure: bool,
    send: ASGISend,
    limit: LogLimit,
    debug: bool | None = None,
    env: str | None = None,
) -> bool:
    """Enforce WebSocket origin policy, closing with 1008 and returning False when refused."""
    origins = headers.getlist("origin") if hasattr(headers, "getlist") else []
    if len(origins) > 1:
        origin_value: str | None = ""
        allowed = False
    else:
        origin_value = origins[0] if origins else headers.get("origin")
        allowed = ws_origin_allowed(app, origin_value, host, is_secure=is_secure)
    if allowed:
        return True
    if (left_out := limit.take()) is not None:
        origin = origin_value or ""
        log_warning(
            app.logger,
            "websocket.untrusted_origin",
            origin=origin if _ORIGIN.fullmatch(origin) else "(not an origin)",
            detail="Refused a handshake from this origin. Set APP_URL to the address that "
            "visitors use, or list the origin in BROADCAST_ALLOWED_ORIGINS.",
            refused_since_last_warning=left_out,
        )
    if debug is None or env is None:
        cfg = getattr(app, "config", None)
        debug = bool(cfg.app.debug) if cfg is not None else False
        env = str(cfg.app.env) if cfg is not None else "production"
    reason = WS_ORIGIN_REASON if diagnostics_enabled(debug=debug, env=env) else ""
    await send({"type": "websocket.close", "code": 1008, "reason": reason})
    return False


def build_karu_websocket(
    scope: dict[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
    *,
    app: Any,
    headers: Any,
    ip: str,
    is_secure: bool,
    host: str,
    path_params: dict[str, str] | None = None,
    middleware_stack: Any = None,
) -> KaruWebSocket:
    """Build a ``KaruWebSocket`` with proxy-resolved headers and optional middleware stack."""
    ws_scope = dict(scope)
    ws_scope["headers"] = headers.raw
    if middleware_stack is not None:
        ws_scope[WS_MIDDLEWARE_SCOPE_KEY] = middleware_stack
    return KaruWebSocket(
        ws_scope,
        receive,
        send,
        app=app,
        path_params=path_params,
        ip=ip,
        is_secure=is_secure,
        host=host,
    )


async def handle_websocket(
    kernel: Kernel,
    scope: dict[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
) -> None:
    """Resolve proxies, enforce host/timeout guards, enter UnitScope, and invoke handler."""
    headers, ip, is_secure, host, hostname = resolve_websocket_proxy_context(kernel._proxies, scope)
    if not check_websocket_hosts(kernel._middleware.global_.items(), hostname, kernel._app.logger):
        await send({"type": "websocket.close", "code": 1008})
        return
    path = normalize_uri(str(scope.get("path", "/")))
    match = kernel._router.match(WEBSOCKET_METHOD, path, host=host)
    if match.kind != "match" or match.route is None:
        await send({"type": "websocket.close", "code": 1000})
        return
    scope = {**scope, WS_ROUTE_SCOPE_KEY: match.route}
    route_stack = kernel._stack_for(match.route)
    if not check_websocket_hosts(route_stack, hostname, kernel._app.logger):
        await send({"type": "websocket.close", "code": 1008})
        return
    debug, env = kernel._limits_and_env()[3:5]
    if not await check_websocket_origin(
        kernel._app,
        headers,
        host,
        is_secure=is_secure,
        send=send,
        limit=kernel._origin_warnings,
        debug=debug,
        env=env,
    ):
        return

    ws_handler: Any = match.route.handler
    await run_websocket(
        kernel._app,
        ws_handler,
        scope,
        receive,
        send,
        headers=headers,
        ip=ip,
        is_secure=is_secure,
        host=host,
        path_params=match.params,
        middleware_stack=route_stack,
        timeout=match.route.timeout,
        path=path,
    )


async def run_websocket(
    app: Any,
    handler: Callable[[KaruWebSocket], Awaitable[Any]],
    scope: dict[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
    *,
    headers: Any,
    ip: str,
    is_secure: bool,
    host: str,
    path_params: dict[str, str] | None = None,
    middleware_stack: Any = None,
    timeout: float | None = None,
    path: str,
    phase: str = "websocket",
) -> None:
    """Run ``handler`` in a UnitScope, report its errors, and close the socket when it ends."""
    if has_nul(str(scope.get("path", "")), scope.get("query_string", b"")):
        await send({"type": "websocket.close", "code": 1008})
        return
    closed = False

    async def _tracked_send(message: dict[str, Any]) -> None:
        nonlocal closed
        if message.get("type") == "websocket.close":
            closed = True
        await send(message)

    def _is_closed() -> bool:
        return closed or ws.application_state == WebSocketState.DISCONNECTED

    ws = build_karu_websocket(
        scope,
        receive,
        _tracked_send,
        app=app,
        headers=headers,
        ip=ip,
        is_secure=is_secure,
        host=host,
        path_params=path_params,
        middleware_stack=middleware_stack,
    )
    reporter = resolve_reporter(app)
    try:
        if (broadcaster := getattr(app, "_broadcaster", None)) is not None:
            await broadcaster.start()  # hear of logouts before the handler checks the user
        async with enter_unit(app, reporter=reporter) as unit:
            unit.set_extra(WS_UNIT_KEY, True)
            if timeout is not None and timeout > 0:
                cm = asyncio.timeout(timeout)
                try:
                    async with cm:
                        await handler(ws)
                except TimeoutError:
                    if not cm.expired():
                        raise
                    await _close_quietly(_tracked_send, _is_closed(), code=1001)
                    return
            else:
                await handler(ws)
    except WebSocketDisconnect:
        return
    except HandshakeRejectedError:
        await _close_quietly(_tracked_send, _is_closed(), code=1008)
        return
    except Exception as exc:
        if reporter is not None:
            with contextlib.suppress(Exception):
                await reporter.report(exc, phase=phase, path=path)
        await _close_quietly(_tracked_send, _is_closed(), code=1011)
        return
    await _close_quietly(_tracked_send, _is_closed(), code=1000)
