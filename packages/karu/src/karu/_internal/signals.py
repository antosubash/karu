"""Graceful-shutdown signal wiring for long-running console commands."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Generator

__all__ = ["stop_on_signals"]


@contextlib.contextmanager
def stop_on_signals(stop_event: asyncio.Event | None) -> Generator[None]:
    """Set ``stop_event`` on SIGTERM/SIGINT while active, then restore default handlers."""
    installed: list[signal.Signals] = []
    loop = asyncio.get_running_loop()
    if stop_event is not None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop_event.set)
                installed.append(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                continue
    try:
        yield
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
