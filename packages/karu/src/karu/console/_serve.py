"""Uvicorn server wrapper whose graceful signal shutdown exits 0 (like queue:work)."""

from __future__ import annotations

import contextlib
import signal
import threading
from collections.abc import Generator

import uvicorn
from uvicorn.server import HANDLED_SIGNALS

__all__ = ["GracefulServer"]


class GracefulServer(uvicorn.Server):
    """``uvicorn.Server`` that does not re-raise the captured SIGTERM/SIGINT after shutdown.

    Stock uvicorn restores the previous handlers and re-raises the signal once the server has
    drained, which kills the process with ``-15`` (and turns Ctrl+C into a KeyboardInterrupt).
    A supervisor-initiated graceful stop should be a clean exit 0, consistent with
    ``queue:work`` and ``schedule:work``.
    """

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
