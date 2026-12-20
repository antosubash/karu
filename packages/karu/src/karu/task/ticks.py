"""Periodic in-process tick tasks bound to an App lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = ["Tick", "TickRunner"]


@dataclass(frozen=True, slots=True)
class Tick:
    """Definition of a periodic task executed inside an isolated app.scope().

    With ``run_on_start=True`` the first run happens as soon as the tick loop starts (without
    delaying the host process) instead of after one ``interval``.
    """

    name: str
    interval: float
    fn: Callable[[], Awaitable[Any] | Any]
    run_on_start: bool = False

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Tick.name must be a non-empty string.")
        if (
            isinstance(self.interval, bool)
            or not math.isfinite(self.interval)
            or self.interval <= 0
        ):
            raise ValueError("Tick.interval must be a finite number > 0.")


class TickRunner:
    """Runs Tick definitions concurrently inside isolated app.scope() blocks.

    Each tick waits up to ``interval`` seconds between runs and wakes immediately
    when ``app.stop_event`` is set or ``stop()`` is called.
    """

    def __init__(self, app: Any, ticks: Sequence[Tick]) -> None:
        self._app = app
        self._ticks = tuple(ticks)
        self._tasks: list[asyncio.Task[Any]] = []
        self._local_stop = asyncio.Event()

    def start(self) -> None:
        """Spawn one asyncio task per registered tick."""
        if self._tasks or not self._ticks:
            return
        self._local_stop.clear()
        for tick in self._ticks:
            task = asyncio.create_task(self._run_tick(tick), name=f"karu-tick:{tick.name}")
            self._tasks.append(task)

    async def stop(self, timeout: float = 5.0) -> None:
        """Signal all tick loops to stop and await clean shutdown."""
        self._local_stop.set()
        if not self._tasks:
            return
        tasks = self._tasks
        self._tasks = []
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _wait_for_stop(self, interval: float) -> bool:
        app_stop: asyncio.Event | None = getattr(self._app, "stop_event", None)
        if self._local_stop.is_set() or (app_stop is not None and app_stop.is_set()):
            return True
        if app_stop is None:
            try:
                await asyncio.wait_for(self._local_stop.wait(), timeout=interval)
                return True
            except TimeoutError:
                return False

        waiters = [
            asyncio.create_task(self._local_stop.wait()),
            asyncio.create_task(app_stop.wait()),
        ]
        try:
            done, pending = await asyncio.wait(
                waiters, timeout=interval, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            return bool(done)
        except asyncio.CancelledError:
            for task in waiters:
                task.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
            raise

    async def _run_once(self, tick: Tick) -> None:
        try:
            async with self._app.scope():
                result = tick.fn()
                if inspect.isawaitable(result):
                    await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._report(tick, exc)

    async def _run_tick(self, tick: Tick) -> None:
        if tick.run_on_start and not self._local_stop.is_set():
            await self._run_once(tick)
        while not await self._wait_for_stop(tick.interval):
            await self._run_once(tick)

    async def _report(self, tick: Tick, exc: BaseException) -> None:
        reporter = getattr(self._app, "error_reporter", None)
        if reporter is None:
            return
        with contextlib.suppress(Exception):
            await reporter.report(exc, phase="tick", tick=tick.name)
