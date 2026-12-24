"""schedule:work stops gracefully on SIGTERM (queue:work already did)."""

from __future__ import annotations

import asyncio
import os
import signal
from typing import ClassVar

from karu._internal.signals import stop_on_signals


async def test_stop_on_signals_sets_event_on_sigterm_and_restores() -> None:
    stop = asyncio.Event()
    with stop_on_signals(stop):
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), timeout=2)
    assert stop.is_set()


async def test_a_nested_stop_on_signals_leaves_the_outer_handlers_in_place() -> None:
    outer, inner = asyncio.Event(), asyncio.Event()
    with stop_on_signals(outer):
        with stop_on_signals(inner):
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.wait_for(inner.wait(), timeout=2)
        assert outer.is_set()
        outer.clear()
        inner.clear()
        os.kill(os.getpid(), signal.SIGTERM)  # kills the test run without a handler
        await asyncio.wait_for(outer.wait(), timeout=2)
    assert not inner.is_set()


async def test_schedule_work_handles_sigterm() -> None:
    from karu.schedule.commands import ScheduleWorkCommand

    class _Clock:
        def now(self):
            from datetime import UTC, datetime

            return datetime.now(UTC)

    class _Sched:
        async def run_due_report(self, app: object) -> object:
            from karu.schedule import ScheduleRunReport

            return ScheduleRunReport()

    class _App:
        stop_event = asyncio.Event()
        clock = _Clock()
        schedule = _Sched()

    class _Ctx:
        args: ClassVar[list[str]] = ["--interval=30"]
        options: ClassVar[dict[str, str]] = {}
        app = _App()

        def info(self, *_a: object) -> None: ...
        def error(self, *_a: object) -> None: ...

    task = asyncio.create_task(ScheduleWorkCommand().handle(_Ctx()))  # ty: ignore[invalid-argument-type]
    await asyncio.sleep(0.1)
    os.kill(os.getpid(), signal.SIGTERM)
    assert await asyncio.wait_for(task, timeout=2) == 0
