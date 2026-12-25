"""Uvicorn server wrapper whose graceful signal shutdown exits 0 (like queue:work)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import signal
import socket
import sys
import threading
from collections.abc import AsyncGenerator, Callable, Generator
from typing import Any, Literal
from urllib.parse import urlsplit

import uvicorn
from uvicorn.server import HANDLED_SIGNALS

from karu._internal.scope import current_unit
from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.log.logger import json_lines_on_stderr, shows_errors_on_stderr
from karu.log.stdlib import RedactingFormatter, StdlibLogHandler

__all__ = [
    "HOST_OPTION",
    "GracefulServer",
    "build_uvicorn_config",
    "serve_in_background",
    "serve_until_stopped",
    "server_messages",
    "shown_host",
    "url_host",
]

# Addresses a browser on this machine also reaches as "localhost".
_LOOPBACK = frozenset({"127.0.0.1", "0.0.0.0"})  # noqa: S104

# How long requests that were cancelled at shutdown get to clean up.
_CUT_OFF_GRACE = 5.0

HOST_OPTION = ValueOption(["--host"], help="Address to listen on (SERVER_HOST).")


def url_host(host: str) -> str:
    """``host`` as it is written in a URL: an IPv6 address goes in brackets."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def shown_host(host: str, app_url: str) -> str:
    """The host to print for a server listening on ``host``.

    ``localhost`` when ``APP_URL`` says so and it reaches the server: mailed links and cookies
    belong to the ``APP_URL`` host.
    """
    if host in _LOOPBACK and urlsplit(app_url).hostname == "localhost":
        return "localhost"
    return url_host(host)


def build_uvicorn_config(
    app: Any,
    *,
    host: str,
    port: int,
    shutdown_timeout: float,
) -> uvicorn.Config:
    """Build the Uvicorn Config used by ``ServeCommand`` and ``ReverbStartCommand``."""
    if not math.isfinite(shutdown_timeout):
        raise ValueError(f"shutdown_timeout must be finite, got {shutdown_timeout!r}")
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        proxy_headers=False,
        lifespan="on",
        log_config=None,
        access_log=False,  # Karu writes its own, without the query string
        timeout_graceful_shutdown=max(0, math.ceil(shutdown_timeout)),
    )


def _point_to_the_log() -> None:
    """Say where the reason is when a failed start was logged somewhere other than stderr.

    The error itself stays in the app log, which redacts it.
    """
    root = logging.getLogger()
    forwarding = next((h for h in root.handlers if isinstance(h, StdlibLogHandler)), None)
    if forwarding is None:
        return
    config = forwarding.current_app().config.log
    if not shows_errors_on_stderr(config):
        print(
            f"The server could not start. LOG_CHANNEL={config.channel} and "
            f"LOG_LEVEL={config.level} keep the reason off this terminal; "
            "use LOG_CHANNEL=stderr and LOG_LEVEL=error to see it.",
            file=sys.stderr,
        )


def server_messages(c: ConsoleContext) -> Callable[[str], None]:
    """How a serving command says where it listens: as the log's JSON when a program reads it."""
    app = c.require_app()
    cfg = app.config
    if app.options.logger is None and json_lines_on_stderr(cfg.log, cfg.app.env):
        return lambda message: app.logger.info("server.listening", detail=message)
    return c.info


async def serve_until_stopped(server: uvicorn.Server) -> int:
    """Serve until stopped, and return the command's exit code.

    A server that could not start, such as on a port in use, exits with 1 like any failed command,
    not with Uvicorn's own code.
    """
    try:
        await server.serve()
    except SystemExit:  # Uvicorn has logged why
        return 1
    return 0


@contextlib.contextmanager
def _redacted_last_resort() -> Generator[None]:
    """Redact the startup errors that ``logging`` prints when nothing configured it.

    That is the case for an app with its own ``Options.logger``.
    """
    log = logging.getLogger("uvicorn.error")
    if log.hasHandlers():
        yield
        return
    unit = current_unit()  # the console runs the serving command inside the app's scope
    secret_keys = unit.app.options.log_secret_keys if unit is not None else ()
    handler = logging.StreamHandler()
    handler.setLevel(logging.WARNING)
    handler.setFormatter(RedactingFormatter(secret_keys))
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)


class _BackgroundServer(uvicorn.Server):
    """A server beside other work in the process, which handles the stop signals itself."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


@contextlib.asynccontextmanager
async def serve_in_background(
    app: Any, *, host: str, port: int, lifespan: Literal["on", "off"], timeout: float = 10.0
) -> AsyncGenerator[int]:
    """Serve an ASGI app until the block exits; yield the port, which is a free one for port 0.

    An address that can't be used raises ``OSError``.
    """
    ipv6 = ":" in host
    with socket.create_server(
        (host, port),
        family=socket.AF_INET6 if ipv6 else socket.AF_INET,
        dualstack_ipv6=ipv6 and socket.has_dualstack_ipv6(),
    ) as sock:
        config = uvicorn.Config(
            app,
            lifespan=lifespan,
            proxy_headers=False,
            log_config=None,
            log_level="warning",
            access_log=False,
        )
        server = _BackgroundServer(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(timeout):
                while not server.started:
                    if task.done():
                        task.result()
                        raise RuntimeError("The server stopped while it was starting.")
                    await asyncio.sleep(0.01)
            yield int(sock.getsockname()[1])
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=timeout)
            except TimeoutError:
                server.force_exit = True
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


class GracefulServer(uvicorn.Server):
    """``uvicorn.Server`` that does not re-raise the captured SIGTERM/SIGINT after shutdown.

    Stock uvicorn restores the previous handlers and re-raises the signal once the server has
    drained, which kills the process with ``-15`` (and turns Ctrl+C into a KeyboardInterrupt).
    A supervisor-initiated graceful stop should be a clean exit 0, consistent with
    ``queue:work`` and ``schedule:work``.
    """

    def __init__(
        self,
        config: uvicorn.Config,
        *,
        on_exit: Callable[[], None] | None = None,
        on_listening: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(config)
        self.on_exit = on_exit
        self.on_listening = on_listening

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        self._finish_requests_before_shutdown()
        try:
            with _redacted_last_resort():
                await super().startup(sockets=sockets)
        finally:
            if not self.started:
                _point_to_the_log()
        if self.started and self.on_listening is not None:
            self.on_listening(self._bound_port())

    def _finish_requests_before_shutdown(self) -> None:
        """Let requests that Uvicorn cancelled unwind and answer before the app shuts down.

        Uvicorn cancels them and goes straight on, so their cleanup and their 503 would be cut
        off by the end of the process.
        """
        lifespan = getattr(self, "lifespan", None)
        if lifespan is None:
            return
        shutdown = lifespan.shutdown

        async def finish_then_shutdown() -> None:
            if tasks := set(self.server_state.tasks):
                await asyncio.wait(tasks, timeout=_CUT_OFF_GRACE)
            await shutdown()

        lifespan.shutdown = finish_then_shutdown

    def _bound_port(self) -> int:
        """The port listened on, which the system chose when the configured one is 0."""
        for server in getattr(self, "servers", []):
            for listener in server.sockets:
                return listener.getsockname()[1]
        return self.config.port

    def handle_exit(self, sig: int, frame: Any) -> None:
        if self.on_exit is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self.on_exit()
            else:
                loop.call_soon_threadsafe(self.on_exit)
        super().handle_exit(sig, frame)

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        original = {sig: signal.signal(sig, self.handle_exit) for sig in HANDLED_SIGNALS}
        try:
            yield
        finally:
            for sig, handler in original.items():
                signal.signal(sig, handler)
