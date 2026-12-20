"""ASGI WebSocket wrapper and kernel dispatch handler for Karu."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from starlette.datastructures import Headers
from starlette.websockets import WebSocket as StarletteWebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from karu._internal.routepattern import normalize_uri
from karu._internal.scope import enter_unit
from karu.web.asgi import resolve_reporter
from karu.web.body import ASGIReceive
from karu.web.send import ASGISend

if TYPE_CHECKING:
    from karu.web.kernel import Kernel

__all__ = ["KaruWebSocket", "WebSocket", "WebSocketDisconnect", "handle_websocket"]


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


async def handle_websocket(
    kernel: Kernel,
    scope: dict[str, Any],
    receive: ASGIReceive,
    send: ASGISend,
) -> None:
    """Resolve proxies, match a WEBSOCKET route, enter UnitScope, and invoke the handler."""
    mutable_headers = Headers(raw=scope.get("headers", [])).mutablecopy()
    client = scope.get("client")
    raw_scheme = str(scope.get("scheme", "ws")).lower()
    http_scheme = "https" if raw_scheme == "wss" else "http"
    ip, is_secure, host = kernel._proxies.apply(
        str(client[0]) if client else "",
        http_scheme,
        mutable_headers,
    )
    path = normalize_uri(str(scope.get("path", "/")))
    match = kernel._router.match("WEBSOCKET", path, host=host)
    if match.kind != "match" or match.route is None:
        await send({"type": "websocket.close", "code": 1000})
        return

    closed = False

    async def _tracked_send(message: dict[str, Any]) -> None:
        nonlocal closed
        if message.get("type") == "websocket.close":
            closed = True
        await send(message)

    ws_scope = dict(scope)
    ws_scope["path_params"] = dict(match.params)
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
    clock = getattr(kernel._app, "clock", None)
    try:
        async with enter_unit(kernel._app, clock=clock, reporter=reporter):
            ws_handler: Any = match.route.handler
            await ws_handler(ws)
    except WebSocketDisconnect:
        return
    except Exception as exc:
        if reporter is not None:
            with contextlib.suppress(Exception):
                await reporter.report(exc, phase="websocket", path=path)
        await _close_quietly(
            _tracked_send,
            closed or ws.application_state == WebSocketState.DISCONNECTED,
            code=1011,
        )
        return
    await _close_quietly(
        _tracked_send,
        closed or ws.application_state == WebSocketState.DISCONNECTED,
        code=1000,
    )
