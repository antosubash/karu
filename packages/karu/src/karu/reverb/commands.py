"""Standalone ``reverb:start`` console command serving the Karu Reverb WebSocket hub."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

import click

from karu._internal.routepattern import normalize_uri
from karu._internal.security_log import LogLimit
from karu.console._click import ValueOption
from karu.console._reload import RELOAD_OPTION
from karu.console._serve import (
    HOST_OPTION,
    GracefulServer,
    build_uvicorn_config,
    serve_until_stopped,
    server_messages,
    url_host,
)
from karu.console.command import ConsoleContext
from karu.reverb.protocol import serve as serve_reverb
from karu.web._readiness import probe_response
from karu.web.asgi import handle_lifespan
from karu.web.body import ASGIReceive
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

type ASGIApp = Callable[[dict[str, Any], ASGIReceive, ASGISend], Coroutine[Any, Any, None]]


def build_reverb_asgi_app(app: Any, *, ws_path: str = DEFAULT_REVERB_PATH) -> ASGIApp:
    """Build a lightweight ASGI 3.0 app serving Reverb WebSockets and health/readiness probes."""
    from karu.web.websocket import (
        check_websocket_hosts,
        check_websocket_origin,
        resolve_websocket_proxy_context,
        run_websocket,
    )

    target_path = normalize_uri(ws_path)
    origin_warnings = LogLimit()
    routes_opts = app.options.routes
    health_path = normalize_uri(routes_opts.health) if routes_opts.health else None
    ready_path = normalize_uri(routes_opts.ready) if routes_opts.ready else None

    async def _startup() -> None:
        await app._serve_startup()
        await app.broadcaster.start()

    async def _asgi(scope: dict[str, Any], receive: ASGIReceive, send: ASGISend) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await handle_lifespan(
                receive, send, _startup, app._shutdown, secret_keys=app.options.log_secret_keys
            )
            return

        if scope_type == "http":
            method = str(scope.get("method", "GET")).upper()
            path = normalize_uri(str(scope.get("path", "/")))
            probe = await probe_response(app, method, path, health=health_path, ready=ready_path)
            resp = probe or text("Not Found", status=404)
            await send_buffered(send, resp, head_request=(method == "HEAD"))
            return

        if scope_type != "websocket":
            return

        path = normalize_uri(str(scope.get("path", "/")))
        if path != target_path:
            await send({"type": "websocket.close", "code": 1000})
            return

        headers, ip, is_secure, host, hostname = resolve_websocket_proxy_context(
            app._proxies, scope
        )
        stacks = app._middleware
        reverb_stack = tuple(stacks.for_name("reverb").items() or stacks.for_name("web").items())
        if not check_websocket_hosts(
            (*stacks.global_.items(), *reverb_stack), hostname, app.logger
        ):
            await send({"type": "websocket.close", "code": 1008})
            return
        if not await check_websocket_origin(
            app,
            headers,
            host,
            is_secure=is_secure,
            send=send,
            limit=origin_warnings,
        ):
            return

        await run_websocket(
            app,
            serve_reverb,
            scope,
            receive,
            send,
            headers=headers,
            ip=ip,
            is_secure=is_secure,
            host=host,
            middleware_stack=reverb_stack,
            path=path,
            phase="reverb.websocket",
        )

    return _asgi


class ReverbStartCommand:
    """Serve the standalone Karu Reverb WebSocket server using Uvicorn."""

    name = "reverb:start"
    manages_lifespan = True
    description = "Run the standalone Reverb WebSocket server with Uvicorn."
    params = (
        HOST_OPTION,
        ValueOption(
            ["--port"],
            type=click.IntRange(0, 65535),
            default=DEFAULT_REVERB_PORT,
            show_default=True,
            help="Port to listen on.",
        ),
        ValueOption(
            ["--path"], default=DEFAULT_REVERB_PATH, show_default=True, help="WebSocket path."
        ),
        RELOAD_OPTION,
    )

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        c.app.check_production()  # before Uvicorn, which would exit with its own code
        cfg = c.app.config
        host = c.params["host"] or cfg.server.host
        port: int = c.params["port"]
        ws_path = normalize_uri(c.params["path"])
        asgi_app = build_reverb_asgi_app(c.app, ws_path=ws_path)
        uv_config = build_uvicorn_config(
            asgi_app,
            host=host,
            port=port,
            shutdown_timeout=cfg.server.shutdown_timeout,
        )

        say = server_messages(c)

        def listening(bound: int) -> None:
            url = f"ws://{url_host(host)}:{bound}{ws_path}"
            say(f"Reverb WebSocket server listening on {url}")

        server = GracefulServer(uv_config, on_exit=c.app.stop_event.set, on_listening=listening)
        if cfg.broadcast.driver == "local":
            c.warning(
                "BROADCAST_DRIVER is 'local': broadcasts from other processes, such as your web "
                "server, won't reach these sockets. Set BROADCAST_DRIVER=redis."
            )
        return await serve_until_stopped(server)
