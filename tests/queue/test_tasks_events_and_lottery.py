"""Tests for Phase 5a Slice 5a-1: lottery, inspiring, task, ticks, event, and EventFake."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console as RichConsole

from karu import db, inspiring, lottery, task
from karu._internal.scope import (
    current_unit,
    enter_unit,
    get_log_attrs,
    merge_cow_attrs,
    set_log_attrs,
)
from karu.console import parse_params
from karu.console.command import ConsoleContext
from karu.db import get_dialect
from karu.db.connection import DB
from karu.db.engine import create_async_db_engine
from karu.db.tx_context import _db_tx_map
from karu.event import Dispatcher, ListenerRegistration
from karu.event.commands import EventListCommand
from karu.queue import QueueManager
from karu.task import Tick, TickRunner
from karu.testing import EventFake, QueueFake

# ---------------------------------------------------------------------------
# karu.lottery
# ---------------------------------------------------------------------------


def test_lottery_odds_callbacks_and_choose() -> None:
    draw = lottery.odds(1, 2).winner(lambda: "won").loser(lambda: "lost")
    with lottery.always_win():
        assert draw.choose() == "won"
        assert draw.choose(3) == ["won", "won", "won"]

    with lottery.always_lose():
        assert draw.choose() == "lost"
        assert draw.choose(2) == ["lost", "lost"]

    with lottery.fix([True, False, True]):
        assert draw.choose() == "won"
        assert draw.choose(4) == ["lost", "won", "won", "lost"]

    # Outside any override, float bounds 0.0 / 1.0 are exact.
    assert lottery.odds(1.0).choose() is True
    assert lottery.odds(0.0).choose() is False
    assert lottery.odds(2, 2).choose(5) == [True, True, True, True, True]
    assert lottery.odds(0, 5).choose(3) == [False, False, False]


def test_lottery_validation_and_nested_context_isolation() -> None:
    with pytest.raises(ValueError):
        lottery.odds(-0.1)
    with pytest.raises(ValueError):
        lottery.odds(1.5)
    with pytest.raises(ValueError):
        lottery.odds(1, 0)
    with pytest.raises(ValueError):
        lottery.odds(-1, 10)
    with pytest.raises(ValueError):
        lottery.odds(float("nan"))
    with pytest.raises(TypeError):
        lottery.odds(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        lottery.odds(1, 2).choose(0)
    with pytest.raises(ValueError), lottery.fix([]):
        pass

    coin = lottery.odds(1, 2)
    with lottery.fix([False, True]):
        assert coin.choose() is False
        with lottery.always_win():
            assert coin.choose() is True
        # Outer sequence resumes where it left off.
        assert coin.choose() is True


async def test_lottery_contextvar_isolation_across_tasks() -> None:
    coin = lottery.odds(0.5)
    results: dict[str, bool] = {}

    async def win_task() -> None:
        with lottery.always_win():
            await asyncio.sleep(0.01)
            results["win"] = coin.choose()

    async def lose_task() -> None:
        with lottery.always_lose():
            await asyncio.sleep(0.01)
            results["lose"] = coin.choose()

    await asyncio.gather(win_task(), lose_task())
    assert results == {"win": True, "lose": False}


# ---------------------------------------------------------------------------
# karu.inspiring
# ---------------------------------------------------------------------------


def test_inspiring_quotes() -> None:
    all_quotes = inspiring.quotes()
    assert isinstance(all_quotes, tuple)
    assert all_quotes is inspiring.QUOTES
    assert len(all_quotes) >= 15
    assert all(isinstance(q, str) and q.strip() for q in all_quotes)
    for _ in range(10):
        assert inspiring.quote() in all_quotes


# ---------------------------------------------------------------------------
# karu.task
# ---------------------------------------------------------------------------


async def test_task_run_both_group_and_sleep() -> None:
    async def delayed(val: Any, delay: float) -> Any:
        await task.sleep(delay)
        return val

    assert await task.run() == []
    results = await task.run(
        lambda: delayed("first", 0.03),
        lambda: delayed("second", 0.01),
        lambda: "sync",
    )
    assert results == ["first", "second", "sync"]

    left, right = await task.both(
        lambda: delayed(10, 0.02),
        lambda: delayed("ok", 0.01),
    )
    assert (left, right) == (10, "ok")

    async with task.Group() as group:
        group.add(lambda: delayed("a", 0.02)).add(lambda: delayed("b", 0.01))
        assert await group.wait() == ["a", "b"]
        assert await group.wait() == ["a", "b"]


async def test_task_map_and_each_respect_concurrency_and_order() -> None:
    active = 0
    peak = 0

    async def worker(idx: int) -> int:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02 if idx % 2 == 0 else 0.005)
        active -= 1
        return idx * 10

    output = await task.map(range(12), worker, concurrency=3)
    assert output == [i * 10 for i in range(12)]
    assert peak <= 3
    assert peak >= 2

    seen: list[int] = []
    await task.each([1, 2, 3, 4], lambda x: seen.append(x), concurrency=2)
    assert sorted(seen) == [1, 2, 3, 4]

    assert await task.map([], worker, concurrency=2) == []
    with pytest.raises(ValueError):
        await task.map([1], worker, concurrency=0)


async def test_task_first_cancels_losers_and_handles_failures() -> None:
    cancelled = asyncio.Event()

    async def slow_loser() -> str:
        try:
            await asyncio.sleep(10)
            return "slow"
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def fast_fail() -> str:
        await asyncio.sleep(0.005)
        raise RuntimeError("boom")

    async def winner() -> str:
        await asyncio.sleep(0.02)
        return "winner"

    result = await task.first(slow_loser, fast_fail, winner)
    assert result == "winner"
    assert cancelled.is_set()

    async def fail_one() -> None:
        raise ValueError("one")

    async def fail_two() -> None:
        raise KeyError("two")

    with pytest.raises(ExceptionGroup) as exc_info:
        await task.first(fail_one, fail_two)
    assert len(exc_info.value.exceptions) == 2

    with pytest.raises(ValueError):
        await task.first()


async def test_task_timeout_and_go() -> None:
    assert await task.timeout(1.0, lambda: "fast") == "fast"

    async def too_slow() -> str:
        await asyncio.sleep(5.0)
        return "never"

    with pytest.raises(TimeoutError):
        await task.timeout(0.03, too_slow)

    spawned: list[str] = []

    class _FakeApp:
        def background(self, fn: Callable[[], Any]) -> None:
            spawned.append(fn())

    async with enter_unit(_FakeApp()):
        task.go(lambda: "bg-job")

    assert spawned == ["bg-job"]


async def test_task_preserves_scope_and_log_attrs_while_clearing_sqlite_tx(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "isolation.sqlite"
    engine, dialect_name = create_async_db_engine(f"sqlite+aiosqlite:///{db_file}")
    database = DB(engine, get_dialect(dialect_name))

    class _MiniApp:
        def __init__(self, database: DB) -> None:
            self.db = database

    app = _MiniApp(database)
    try:
        async with enter_unit(app) as parent_unit:
            tok = set_log_attrs(merge_cow_attrs(get_log_attrs(), {"req_id": "abc-123"}))
            try:
                async with db.transaction():
                    assert db.in_transaction() is True
                    assert db.in_transaction(database) is True
                    assert len(_db_tx_map.get()) == 1

                    async def child(idx: int) -> dict[str, Any]:
                        return {
                            "idx": idx,
                            "same_unit": current_unit() is parent_unit,
                            "attrs": dict(get_log_attrs()),
                            "in_tx": db.in_transaction(),
                            "in_db_tx": db.in_transaction(database),
                            "tx_map_len": len(_db_tx_map.get()),
                        }

                    results = await task.run(lambda: child(1), lambda: child(2))
                    for item in results:
                        assert item["same_unit"] is True
                        assert item["attrs"] == {"req_id": "abc-123"}
                        assert item["in_tx"] is False
                        assert item["in_db_tx"] is False
                        assert item["tx_map_len"] == 0

                    # Parent transaction state remains intact after children return.
                    assert db.in_transaction() is True
                    assert db.in_transaction(database) is True
                    assert len(_db_tx_map.get()) == 1
            finally:
                set_log_attrs(())
                _ = tok
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# karu.task.TickRunner
# ---------------------------------------------------------------------------


async def test_tick_runner_runs_isolates_errors_and_stops_immediately() -> None:
    reported: list[tuple[BaseException, dict[str, Any]]] = []
    runs: list[str] = []
    tick_seen_units: list[Any] = []

    class _Reporter:
        async def report(self, exc: BaseException, **context: Any) -> None:
            reported.append((exc, context))

    class _TickApp:
        def __init__(self) -> None:
            self.stop_event = asyncio.Event()
            self.error_reporter = _Reporter()

        def scope(self) -> Any:
            return enter_unit(self)

    app = _TickApp()

    async def healthy() -> None:
        unit = current_unit()
        assert unit is not None
        tick_seen_units.append(unit)
        runs.append("ok")

    async def failing() -> None:
        raise RuntimeError("tick-boom")

    with pytest.raises(ValueError):
        Tick(name="", interval=1.0, fn=healthy)
    with pytest.raises(ValueError):
        Tick(name="bad", interval=0.0, fn=healthy)

    runner = TickRunner(
        app,
        [
            Tick(name="healthy", interval=0.02, fn=healthy),
            Tick(name="failing", interval=0.02, fn=failing),
        ],
    )
    runner.start()
    await asyncio.sleep(0.09)

    assert len(runs) >= 2
    assert len({id(u) for u in tick_seen_units}) == len(runs)
    assert reported
    assert all(isinstance(exc, RuntimeError) for exc, _ in reported)
    assert all(ctx.get("phase") == "tick" and ctx.get("tick") == "failing" for _, ctx in reported)

    # Setting app.stop_event should wake long-interval ticks immediately.
    slow_runner = TickRunner(app, [Tick(name="slow", interval=60.0, fn=healthy)])
    slow_runner.start()
    start = time.monotonic()
    app.stop_event.set()
    await slow_runner.stop(timeout=1.0)
    await runner.stop(timeout=1.0)
    assert (time.monotonic() - start) < 1.0


# ---------------------------------------------------------------------------
# karu.event + EventFake + EventListCommand
# ---------------------------------------------------------------------------


@dataclass
class _BaseEvent:
    name: str


@dataclass
class _OrderPlaced(_BaseEvent):
    total: int


@dataclass
class _UserRegistered:
    email: str


class _FakeTx:
    def __init__(self) -> None:
        self._callbacks: list[Callable[[], Awaitable[Any] | Any]] = []

    def after_commit(self, fn: Callable[[], Awaitable[Any] | Any]) -> None:
        self._callbacks.append(fn)

    async def commit(self) -> None:
        pending = self._callbacks
        self._callbacks = []
        for cb in pending:
            res = cb()
            if inspect.isawaitable(res):
                await res

    def rollback(self) -> None:
        self._callbacks.clear()


async def test_event_fake_assertions_except_and_cleanup() -> None:
    d1 = Dispatcher()
    d2 = Dispatcher()
    real_calls: list[str] = []
    d1.listen(_OrderPlaced, lambda ev: real_calls.append(f"order:{ev.name}"))
    d1.listen(_UserRegistered, lambda ev: real_calls.append(f"user:{ev.email}"))
    d2.listen(_OrderPlaced, lambda ev: real_calls.append(f"d2:{ev.name}"))

    with EventFake(d1) as fake:
        fake.assert_nothing_dispatched()
        await d1.dispatch(_OrderPlaced(name="o1", total=50))
        await d1.dispatch(_OrderPlaced(name="o2", total=100))
        await d2.dispatch(_OrderPlaced(name="other-app", total=1))

        assert len(fake.dispatched()) == 2
        assert len(fake.dispatched(_OrderPlaced)) == 2
        fake.assert_dispatched(_OrderPlaced)
        fake.assert_dispatched(_BaseEvent, lambda ev: ev.name == "o2")
        fake.assert_dispatched_times(_OrderPlaced, 2)
        fake.assert_not_dispatched(_UserRegistered)

        with pytest.raises(AssertionError):
            fake.assert_dispatched(_OrderPlaced, lambda ev: ev.total == 999)
        with pytest.raises(AssertionError):
            fake.assert_dispatched_times(_OrderPlaced, 1)
        with pytest.raises(AssertionError):
            fake.assert_not_dispatched(_OrderPlaced)
        with pytest.raises(AssertionError):
            fake.assert_nothing_dispatched()

    # Only d2 ran real listeners during the fake block; d1 is restored after exit.
    assert real_calls == ["d2:other-app"]
    assert d1.interceptor is None

    with EventFake(d1, except_=[_UserRegistered]) as fake_except:
        await d1.dispatch(_OrderPlaced(name="suppressed", total=10))
        await d1.dispatch(_UserRegistered(email="a@example.com"))
        fake_except.assert_dispatched_times(_OrderPlaced, 1)
        fake_except.assert_dispatched_times(_UserRegistered, 1)

    assert real_calls == ["d2:other-app", "user:a@example.com"]


async def test_event_and_queue_fakes_can_be_entered_twice() -> None:
    dispatcher = Dispatcher()
    ran: list[Any] = []
    dispatcher.listen(_UserRegistered, ran.append)
    event = _UserRegistered(email="a@example.com")
    events = EventFake(dispatcher, except_=[_UserRegistered])
    async with events:
        with events:
            await dispatcher.dispatch(event)
        await dispatcher.dispatch(event)
    assert ran == [event, event]
    assert dispatcher.interceptor is None

    manager = QueueManager()
    jobs = QueueFake(manager)
    async with jobs:
        with jobs:
            pass
        assert manager.interceptor is not None
    assert manager.interceptor is None


async def test_listen_queued_with_after_commit() -> None:
    from karu._internal.scope import bind_tx, reset_tx

    dispatcher = Dispatcher()
    queued_calls: list[tuple[str, str | None, str]] = []
    inline_calls: list[str] = []

    async def on_order(ev: _OrderPlaced) -> None:
        inline_calls.append(ev.name)

    async def mock_enqueue(reg: ListenerRegistration, ev: Any) -> None:
        queued_calls.append((reg.name, reg.queue, ev.name))

    dispatcher.listen_queued(
        _OrderPlaced,
        on_order,
        queue="emails",
        name="send_receipt",
    )
    reg = dispatcher.registrations()[0]
    assert reg.queued is True
    assert reg.after_commit is True
    assert reg.queue == "emails"
    assert reg.name == "send_receipt"

    # Without queue_dispatch configured, falls back to inline handler.
    await dispatcher.dispatch(_OrderPlaced(name="inline", total=1))
    assert inline_calls == ["inline"]
    assert queued_calls == []

    dispatcher.set_queue_dispatch(mock_enqueue)

    # Outside tx: enqueued immediately.
    await dispatcher.dispatch(_OrderPlaced(name="now", total=2))
    assert queued_calls == [("send_receipt", "emails", "now")]
    queued_calls.clear()

    # Inside committed tx: deferred until commit.
    tx = _FakeTx()
    tok = bind_tx(tx)
    try:
        await dispatcher.dispatch(_OrderPlaced(name="tx-ok", total=3))
        assert queued_calls == []
    finally:
        reset_tx(tok)
    await tx.commit()
    assert queued_calls == [("send_receipt", "emails", "tx-ok")]
    queued_calls.clear()

    # Inside rolled-back tx: discarded.
    tx_rb = _FakeTx()
    tok = bind_tx(tx_rb)
    try:
        await dispatcher.dispatch(_OrderPlaced(name="tx-rb", total=4))
        assert queued_calls == []
    finally:
        reset_tx(tok)
    tx_rb.rollback()
    assert queued_calls == []


async def test_event_list_command_renders_rich_table() -> None:
    dispatcher = Dispatcher()

    async def send_mail(ev: _UserRegistered) -> None:
        return None

    dispatcher.listen(_OrderPlaced, lambda ev: None)
    dispatcher.listen_queued(
        _UserRegistered,
        send_mail,
        queue="mail",
        name="app.listeners.send_mail",
    )

    class _FakeApp:
        events = dispatcher

    cmd = EventListCommand()
    assert cmd.name == "event:list"

    buf = StringIO()
    ctx = ConsoleContext(
        app=_FakeApp(),
        console=RichConsole(file=buf, force_terminal=False, width=120),
        params=parse_params(cmd),
    )
    code = await cmd.handle(ctx)
    assert code == 0
    out = buf.getvalue()
    assert "Registered Events" in out
    assert "_OrderPlaced" in out
    assert "_UserRegistered" in out
    assert "app.listeners.send_mail" in out
    assert "mail" in out

    missing_buf = StringIO()
    missing_ctx = ConsoleContext(
        app=None,
        console=RichConsole(file=missing_buf, force_terminal=False, width=120),
        params=parse_params(cmd),
    )
    assert await cmd.handle(missing_ctx) == 1
