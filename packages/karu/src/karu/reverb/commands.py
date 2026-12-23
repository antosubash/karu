"""Standalone ``reverb:start`` console command serving the Karu Reverb WebSocket hub."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from karu._internal.routepattern import normalize_uri
from karu._internal.scope import enter_unit
from karu.console._args import flag_value
from karu.console._serve import GracefulServer, build_uvicorn_config
from karu.console.command import ConsoleContext
from karu.reverb.protocol import serve as serve_reverb
from karu.web._readiness import build_readiness_response
from karu.web.asgi import handle_lifespan, resolve_reporter
from karu.web.body import ASGIReceive
from karu.web.proxy import Proxies, parse_proxies
from karu.web.response import text
from karu.web.send import ASGISend, send_buffered

__all__ = [
    "DEFAULT_REVERB_PATH",
    "DEFAULT_REVERB_PORT",
    "ReverbStartCommand",
    "build_reverb_asgi_app",
]

DEFAULT_REVERB_PORT = 8080
DEFAULT_REVERB_PATH = "/ws"
_logger = logging.getLogger("karu.reverb")

type ASGIApp = Callable[[dict[str, Any], ASGIReceive, ASGISend], Coroutine[Any, Any, None]]


def build_reverb_asgi_app(app: Any, *, ws_path: str = DEFAULT_REVERB_PATH) -> ASGIApp:
    """Build a lightweight ASGI 3.0 app serving Reverb WebSockets and health/readiness probes."""
    from karu.web.websocket import (
        build_karu_websocket,
        check_websocket_hosts,
        check_websocket_origin,
        resolve_websocket_proxy_context,
    )

    target_path = normalize_uri(ws_path)
    routes_opts = getattr(getattr(app, "options", None), "routes", None)
    raw_health = getattr(routes_opts, "health", "/up")
    health_path = normalize_uri(raw_health) if raw_health else None
    raw_ready = getattr(routes_opts, "ready", None)
    ready_path = normalize_uri(raw_ready) if raw_ready else None

    async def _startup() -> None:
        startup_fn = getattr(app, "_serve_startup", None)
        if callable(startup_fn):
            await startup_fn()
        broadcaster = getattr(app, "broadcaster", None)
        if broadcaster is not None and callable(getattr(broadcaster, "start", None)):
            await broadcaster.start()

    async def _shutdown() -> None:
        shutdown_fn = getattr(app, "_shutdown", None)
        if callable(shutdown_fn):
            await shutdown_fn()

    async def _asgi(scope: dict[str, Any], receive: ASGIReceive, send: ASGISend) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await handle_lifespan(receive, send, _startup, _shutdown)
            return

        if scope_type == "http":
            method = str(scope.get("method", "GET")).upper()
            path = normalize_uri(str(scope.get("path", "/")))
            if health_path is not None and method in ("GET", "HEAD") and path == health_path:
                await send_buffered(send, text("ok", status=200), head_request=(method == "HEAD"))
                return
            if ready_path is not None and method in ("GET", "HEAD") and path == ready_path:
                resp = await build_readiness_response(app)
                await send_buffered(send, resp, head_request=(method == "HEAD"))
                return
            await send_buffered(
                send, text("Not Found", status=404), head_request=(method == "HEAD")
            )
            return

        if scope_type != "websocket":
            return

        path = normalize_uri(str(scope.get("path", "/")))
        if path != target_path:
            await send({"type": "websocket.close", "code": 1000})
            return

        proxies = getattr(app, "_proxies", None)
        if proxies is None:
            cfg = getattr(app, "config", None)
            proxies = parse_proxies(*cfg.server.trusted_proxies) if cfg is not None else Proxies()
        headers, ip, is_secure, host, hostname = resolve_websocket_proxy_context(proxies, scope)
        middleware = getattr(app, "_middleware", None)
        reverb_stack: tuple[Any, ...] | None = None
        if middleware is not None:
            custom_reverb = tuple(middleware.for_name("reverb").items())
            reverb_stack = (
                custom_reverb if custom_reverb else tuple(middleware.for_name("web").items())
            )
            if not check_websocket_hosts(middleware.global_.items(), hostname) or (
                not check_websocket_hosts(reverb_stack, hostname)
            ):
                await send({"type": "websocket.close", "code": 1008})
                return
        if not await check_websocket_origin(
            app,
            headers,
            host,
            is_secure=is_secure,
            send=send,
            logger=_logger,
        ):
            return

        ws = build_karu_websocket(
            scope,
            receive,
            send,
            app=app,
            headers=headers,
            ip=ip,
            is_secure=is_secure,
            host=host,
            middleware_stack=reverb_stack,
        )
        reporter = resolve_reporter(app)
        try:
            async with enter_unit(app, reporter=reporter):
                await serve_reverb(ws)
        except Exception as exc:
            if reporter is not None:
                with contextlib.suppress(Exception):
                    await reporter.report(exc, phase="reverb.websocket", path=path)
            with contextlib.suppress(Exception):
                await send({"type": "websocket.close", "code": 1011})

    return _asgi


class ReverbStartCommand:
    """Serve the standalone Karu Reverb WebSocket server using Uvicorn."""

    name = "reverb:start"
    manages_lifespan = True
    description = "Run the standalone Reverb WebSocket server with Uvicorn."
    usage = "reverb:start [--host=<host>] [--port=<port>] [--path=<ws_path>]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("reverb:start requires an application instance.")
            return 1
        cfg = c.app.config
        host = flag_value(c.args, "--host") or cfg.server.host
        port_raw = flag_value(c.args, "--port")
        if port_raw is not None:
            try:
                port = int(port_raw)
            except ValueError:
                c.error(f"Invalid port: {port_raw!r}")
                return 1
            if not (0 <= port <= 65535):
                c.error(f"Invalid port: {port_raw!r} (must be between 0 and 65535)")
                return 1
        else:
            port = DEFAULT_REVERB_PORT
        ws_path = normalize_uri(flag_value(c.args, "--path") or DEFAULT_REVERB_PATH)
        asgi_app = build_reverb_asgi_app(c.app, ws_path=ws_path)
        uv_config = build_uvicorn_config(
            asgi_app,
            host=host,
            port=port,
            shutdown_timeout=cfg.server.shutdown_timeout,
        )
        server = GracefulServer(uv_config)
        if hasattr(server, "on_exit"):
            server.on_exit = c.app.stop_event.set
        display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        c.info(f"Reverb WebSocket server listening on ws://{display_host}:{port}{ws_path}")
        await server.serve()
        return 0
