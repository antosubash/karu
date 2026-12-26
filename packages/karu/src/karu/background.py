"""Tracked post-commit background task group bound to an App instance."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.callables import await_if_needed
from karu._internal.errors import ScopeError, ShutdownError
from karu._internal.lifecycle import Finisher, OnceStore
from karu._internal.scope import (
    UnitScope,
    after_commit,
    create_background_context,
    current_unit,
    require_app,
)
from karu.web.asgi import resolve_reporter

type BackgroundFn = Callable[[], Awaitable[Any] | Any]

__all__ = ["BackgroundFn", "BackgroundGroup", "background"]


class BackgroundGroup:
    """Tracks background asyncio tasks spawned by an App and drains them on shutdown."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed: bool = False

    def reopen(self) -> None:
        """Allow scheduling new tasks again when an App is restarted."""
        self._closed = False

    @property
    def pending_count(self) -> int:
        return len(self._tasks)

    def spawn(self, fn: BackgroundFn) -> None:
        """Schedule fn to run after the active transaction commits in an isolated context."""
        if self._closed:
            raise ShutdownError("BackgroundGroup is closed; cannot schedule new tasks.")
        unit = current_unit()
        if unit is not None and unit.app is not self._app:
            raise ScopeError(
                "Cannot schedule background work on one App from inside another App's scope."
            )
        if unit is None:
            unit = UnitScope(
                self._app,
                clock=getattr(self._app, "clock", None),
                finisher=Finisher(),
                once=OnceStore(),
                request=None,
            )
        bg_ctx = create_background_context(unit)

        def _launch() -> None:
            if self._closed:
                raise ShutdownError("BackgroundGroup is closed; cannot schedule new tasks.")
            task = asyncio.create_task(self._run(fn), context=bg_ctx)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        after_commit(_launch)

    async def _run(self, fn: BackgroundFn) -> None:
        unit = current_unit()
        reporter = resolve_reporter(self._app)
        try:
            await await_if_needed(fn())
        except ShutdownError as exc:
            if not self._is_stopping():
                await self._report(exc, reporter)
        except asyncio.CancelledError:
            if not self._is_stopping():
                raise
        except Exception as exc:
            await self._report(exc, reporter)
        finally:
            if unit is not None and unit.finisher is not None:
                await unit.finisher.close(reporter)

    def _is_stopping(self) -> bool:
        stop_event: asyncio.Event | None = getattr(self._app, "stop_event", None)
        return stop_event.is_set() if stop_event is not None else False

    async def _report(self, exc: BaseException, reporter: Any) -> None:
        if reporter is None:
            return
        with contextlib.suppress(Exception):
            await reporter.report(exc, phase="background")

    async def wait(self, timeout: float | None = None) -> bool:
        """Wait for all tracked tasks (including ones spawned by running tasks) to finish."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._tasks:
            pending = tuple(self._tasks)
            if deadline is None:
                # Not gather(): it returns at once for finished tasks, before they leave the set.
                await asyncio.wait(pending)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _, still_pending = await asyncio.wait(pending, timeout=remaining)
            if still_pending:
                return False
        return True

    async def wait_all(self, cache: Any = None, timeout: float | None = None) -> bool:
        """Wait for background tasks and in-flight ``cache.flexible()`` refreshes to drain."""
        deadline = None if timeout is None else time.monotonic() + timeout

        def _remaining() -> float | None:
            return None if deadline is None else max(0.0, deadline - time.monotonic())

        while True:
            if not await self.wait(timeout=_remaining()):
                return False
            if cache is None:
                return True
            if not await cache.wait_refresh(timeout=_remaining()):
                return False
            if not self._tasks and cache.refresh_pending() == 0:
                return True

    async def shutdown(self, timeout: float = 30.0) -> None:
        """Signal shutdown, wait up to timeout for tasks, then cancel stragglers."""
        self._closed = True
        stop_event: asyncio.Event | None = getattr(self._app, "stop_event", None)
        if stop_event is not None:
            stop_event.set()
        finished = await self.wait(timeout=timeout)
        if finished:
            return
        grace_deadline = time.monotonic() + 1.0
        while self._tasks:
            remaining = grace_deadline - time.monotonic()
            if remaining <= 0:
                break
            pending = tuple(self._tasks)
            for task in pending:
                task.cancel()
            done, _ = await asyncio.wait(pending, timeout=remaining)
            for task in done:
                if not task.cancelled():
                    with contextlib.suppress(Exception):
                        task.exception()


def background(fn: BackgroundFn) -> None:
    """Spawn a tracked background task on the active UnitScope's App."""
    require_app("karu.background").background(fn)
