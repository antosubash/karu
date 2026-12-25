"""Stop signals and cancellation of long-running work."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Generator
from contextvars import ContextVar

__all__ = [
    "being_cancelled",
    "clear_cancellation",
    "keep_signal_handlers",
    "stop_on_signals",
    "wait_for_stop",
]


# The events that the signal handlers of an enclosing ``stop_on_signals`` set.
_stop_events: ContextVar[list[asyncio.Event] | None] = ContextVar("karu_stop_events", default=None)


@contextlib.contextmanager
def stop_on_signals(stop_event: asyncio.Event | None) -> Generator[None]:
    """Set ``stop_event`` on SIGTERM/SIGINT while active, then restore default handlers.

    Inside another ``stop_on_signals``, such as in a scheduled ``queue:work``, the outer handlers
    stay in place and set both events.
    """
    if stop_event is None:
        yield
        return
    enclosing = _stop_events.get()
    if enclosing is not None:
        enclosing.append(stop_event)
        try:
            yield
        finally:
            enclosing.remove(stop_event)
        return
    events = [stop_event]

    def _stop() -> None:
        for event in events:
            event.set()

    installed: list[signal.Signals] = []
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, _stop)
            installed.append(sig)
    token = _stop_events.set(events)
    try:
        yield
    finally:
        _stop_events.reset(token)
        for sig in installed:
            loop.remove_signal_handler(sig)


@contextlib.contextmanager
def keep_signal_handlers() -> Generator[None]:
    """Let ``stop_on_signals`` inside leave the handlers of the process alone.

    For a command that runs within another program, such as a web server with its own handlers.
    That one has to set the app's ``stop_event`` when it stops. Without such a program, or inside
    another ``stop_on_signals``, this changes nothing.
    """
    has_none = signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
    if has_none or _stop_events.get() is not None:
        yield
        return
    token = _stop_events.set([])
    try:
        yield
    finally:
        _stop_events.reset(token)


async def wait_for_stop(*events: asyncio.Event, delay: float) -> bool:
    """Wait up to ``delay`` seconds; return True as soon as one of ``events`` is set."""
    if any(event.is_set() for event in events):
        return True
    waiters = [asyncio.create_task(event.wait()) for event in events]
    try:
        done, _ = await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
        return bool(done)
    finally:
        for waiter in waiters:
            waiter.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)


def being_cancelled() -> bool:
    """Whether someone cancelled the current task, as opposed to its code raising the error."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def clear_cancellation() -> None:
    """Take back every cancellation of the current task, so that it can go on."""
    task = asyncio.current_task()
    while task is not None and task.cancelling():
        task.uncancel()
