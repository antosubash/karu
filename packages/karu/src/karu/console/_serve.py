"""Uvicorn server wrapper whose graceful signal shutdown exits 0 (like queue:work)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import math
import signal
import socket
import threading
from collections.abc import Callable, Generator
from typing import Any

import uvicorn
from uvicorn.server import HANDLED_SIGNALS

from karu.log.logger import create_logger, shows_errors_on_stderr
from karu.log.stdlib import StdlibLogHandler

__all__ = ["GracefulServer", "build_uvicorn_config"]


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
        timeout_graceful_shutdown=max(0, math.ceil(shutdown_timeout)),
    )


class _StderrHandler(StdlibLogHandler):
    """Emit records on stderr, redacted the way ``app`` redacts its own log."""

    def __init__(self, app: Any) -> None:
        super().__init__()
        self._logger = create_logger(
            dataclasses.replace(app.config.log, channel="stderr", level="error"),
            env=app.config.app.env,
            extra_processors=app.options.log_extra_processors,
            extra_secret_keys=app.options.log_secret_keys,
        )

    def target(self) -> Any:
        return self._logger


@contextlib.contextmanager
def _startup_errors_on_stderr() -> Generator[None]:
    """Show why the server can't start even when the app log goes to a file or nowhere."""
    root = logging.getLogger()
    forwarding = next((h for h in root.handlers if isinstance(h, StdlibLogHandler)), None)
    app = forwarding.current_app() if forwarding is not None else None
    if app is None or shows_errors_on_stderr(app.config.log):
        yield
        return
    handler = _StderrHandler(app)
    handler.setLevel(logging.ERROR)
    log = logging.getLogger("uvicorn.error")
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)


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
    ) -> None:
        super().__init__(config)
        self.on_exit = on_exit

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        with _startup_errors_on_stderr():
            await super().startup(sockets=sockets)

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
