"""ASGI WebSocket wrapper and kernel dispatch handler for Karu."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from starlette.websockets import WebSocket as StarletteWebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from karu._internal.routepattern import WEBSOCKET_METHOD, normalize_uri
from karu._internal.scope import enter_unit
from karu.middleware.security import TrustHosts
from karu.reverb.handshake import WS_MIDDLEWARE_SCOPE_KEY
from karu.web._ws_origin import WS_ORIGIN_REASON, ws_origin_allowed
from karu.web.asgi import resolve_proxy_context, resolve_reporter
from karu.web.body import ASGIReceive
from karu.web.form import extract_hostname
from karu.web.reasons import diagnostics_enabled
from karu.web.send import ASGISend

if TYPE_CHECKING:
    from karu.web.kernel import Kernel

__all__ = ["KaruWebSocket", "WebSocket", "WebSocketDisconnect", "handle_websocket"]

_logger = logging.getLogger("karu.web")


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


def _check_hosts(items: Any, hostname: str) -> bool:
    return all(not (isinstance(mw, TrustHosts) and not mw.allows_host(hostname)) for mw in items)


async def handle_websocket(
    kernel: Kernel,
    scope: dict[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
) -> None:
    """Resolve proxies, enforce host/timeout guards, enter UnitScope, and invoke handler."""
    raw_scheme = str(scope.get("scheme", "ws")).lower()
    http_scheme = "https" if raw_scheme == "wss" else "http"
    headers, ip, is_secure, host = resolve_proxy_context(kernel._proxies, scope, scheme=http_scheme)
    hostname = extract_hostname(host.strip()) if host else ""
    if not _check_hosts(kernel._middleware.global_.items(), hostname):
        await send({"type": "websocket.close", "code": 1008})
        return
    path = normalize_uri(str(scope.get("path", "/")))
    match = kernel._router.match(WEBSOCKET_METHOD, path, host=host)
    if match.kind != "match" or match.route is None:
        await send({"type": "websocket.close", "code": 1000})
        return
    if not _check_hosts(kernel._stack_for(match.route), hostname):
        await send({"type": "websocket.close", "code": 1008})
        return
    if not ws_origin_allowed(kernel._app, headers.get("origin"), host, is_secure=is_secure):
        _logger.warning("websocket handshake from origin %r refused", headers.get("origin"))
        debug, env = kernel._limits_and_env()[3:5]
        reason = WS_ORIGIN_REASON if diagnostics_enabled(debug=debug, env=env) else ""
        await send({"type": "websocket.close", "code": 1008, "reason": reason})
        return

    closed = False

    async def _tracked_send(message: dict[str, Any]) -> None:
        nonlocal closed
        if message.get("type") == "websocket.close":
            closed = True
        await send(message)

    def _is_closed() -> bool:
        return closed or ws.application_state == WebSocketState.DISCONNECTED

    ws_scope = dict(scope)
    ws_scope["headers"] = headers.raw
    ws_scope[WS_MIDDLEWARE_SCOPE_KEY] = kernel._stack_for(match.route)
    ws = KaruWebSocket(
        ws_scope,
        receive,
        _tracked_send,
        app=kernel._app,
        path_params=match.params,
        ip=ip,
        is_secure=is_secure,
        host=host,
    )
    reporter = resolve_reporter(kernel._app)
    timeout = match.route.timeout
    try:
        async with enter_unit(kernel._app, reporter=reporter):
            ws_handler: Any = match.route.handler
            if timeout is not None and timeout > 0:
                cm = asyncio.timeout(timeout)
                try:
                    async with cm:
                        await ws_handler(ws)
                except TimeoutError:
                    if not cm.expired():
                        raise
                    await _close_quietly(_tracked_send, _is_closed(), code=1001)
                    return
            else:
                await ws_handler(ws)
    except WebSocketDisconnect:
        return
    except Exception as exc:
        if reporter is not None:
            with contextlib.suppress(Exception):
                await reporter.report(exc, phase="websocket", path=path)
        await _close_quietly(_tracked_send, _is_closed(), code=1011)
        return
    await _close_quietly(_tracked_send, _is_closed(), code=1000)
