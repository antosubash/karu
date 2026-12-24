"""Regression tests: Repository, MemoRepository, CacheManager, locks and cache commands."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from karu import App, Options, StartupError
from karu._internal.clock import FrozenClock
from karu.cache import AtomicLock, CacheManager, MemoryStore, Repository
from karu.finish import on_finish
from karu.testing import CommandTester, TestClient


@pytest.fixture
async def app() -> AsyncGenerator[App]:
    app = App(Options())
    async with app.scope():
        yield app
    await app.close()


async def test_remember_and_flexible_return_the_stored_form_from_the_first_call() -> None:
    repo = Repository(MemoryStore())
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(2):
        assert await repo.remember("r", 60, lambda: (moment,)) == [moment.isoformat()]
        assert await repo.flexible("f", 60, 60, lambda: (moment,)) == [moment.isoformat()]


async def test_flexible_waiters_do_not_share_one_object() -> None:
    repo = Repository(MemoryStore())

    async def factory() -> list[int]:
        await asyncio.sleep(0)
        return [1]

    values = await asyncio.gather(*(repo.flexible("k", 60, 60, factory) for _ in range(3)))
    values[1].append(2)
    assert values == [[1], [1, 2], [1]]


async def test_remember_uses_the_default_ttl() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    manager = CacheManager(clock=clock)
    manager.register("short", MemoryStore(clock=clock), default_ttl=5)
    short, memo = manager.use("short"), manager.memo("short")
    await short.remember("a", None, lambda: 1)
    await short.remember_forever("b", lambda: 1)
    await memo.remember_forever("c", lambda: 1)
    clock.travel(timedelta(seconds=6))
    assert await short.many(["a", "b", "c"]) == {"a": None, "b": 1, "c": 1}


async def test_flexible_rejects_a_factory_that_waits_for_itself() -> None:
    repo = Repository(MemoryStore())

    async def outer() -> Any:
        return await repo.flexible("inner", 1, 1, lambda: repo.flexible("outer", 1, 1, outer))

    with pytest.raises(RuntimeError, match="waits for its own value"):
        await asyncio.wait_for(repo.flexible("outer", 1, 1, outer), 2)
    assert await repo.flexible("outer", 1, 1, lambda: "ok") == "ok"


async def test_a_task_started_by_a_factory_may_wait_for_its_value() -> None:
    repo = Repository(MemoryStore())
    tasks: list[asyncio.Task[Any]] = []

    async def factory() -> str:
        tasks.append(asyncio.create_task(repo.flexible("k", 1, 1, lambda: "second")))
        await asyncio.sleep(0.01)
        return "value"

    assert await repo.flexible("k", 1, 1, factory) == "value"
    assert await tasks[0] == "value"


async def test_a_refresh_started_by_a_factory_may_wait_for_it() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    repo = Repository(MemoryStore(clock=clock), clock=clock)
    await repo.flexible("nav", 1, 60, lambda: "old nav")
    clock.travel(timedelta(seconds=2))

    async def page() -> Any:
        nav = await repo.flexible("nav", 1, 60, lambda: repo.flexible("page", 1, 60, page))
        await asyncio.sleep(0.01)
        return f"page with {nav}"

    assert await repo.flexible("page", 1, 60, page) == "page with old nav"
    assert await repo.wait_refresh(timeout=2)
    assert await repo.get("nav") == "page with old nav"


async def test_a_finished_refresh_is_not_served_after_forget(app: App) -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    repo = Repository(MemoryStore(clock=clock), clock=clock)
    finishing, release = asyncio.Event(), asyncio.Event()

    async def slow_cleanup() -> None:
        finishing.set()
        await release.wait()

    def refresh() -> str:
        on_finish(slow_cleanup)
        return "refreshed"

    await repo.flexible("k", 1, 60, lambda: "first")
    clock.travel(timedelta(seconds=2))
    assert await repo.flexible("k", 1, 60, refresh) == "first"
    await finishing.wait()
    await repo.forget("k")
    try:
        assert await asyncio.wait_for(repo.flexible("k", 1, 60, lambda: "new"), 2) == "new"
    finally:
        release.set()
        await repo.close()


async def test_memo_values_are_copies_and_writes_are_read_back(app: App) -> None:
    memo = app.cache.memo()
    await memo.put("k", (1,), 60)
    first = await memo.get("k")
    assert first == [1]
    first.append(2)
    assert await memo.get("k") == [1]
    assert (await memo.many(["k"]))["k"] == [1]
    remembered = await memo.remember("r", 60, lambda: {"a": 1})
    remembered["a"] = 2
    assert await memo.remember("r", 60, dict) == {"a": 1}
    await memo.put("k", "gone", 0)
    assert await memo.get("k", "miss") == "miss"


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_lock_needs_a_real_duration(seconds: float) -> None:
    with pytest.raises(ValueError, match="positive and finite"):
        AtomicLock(MemoryStore(), "job", seconds)


async def test_stores_must_include_the_default() -> None:
    with pytest.raises(ValueError, match="default"):
        CacheManager({"redis": MemoryStore()})
    with pytest.raises(StartupError) as caught:
        async with TestClient(App(Options(cache_stores={"redis": MemoryStore()}))):
            pass
    assert caught.group_contains(ValueError, match="cache_stores must include a 'default'")


async def test_cache_commands_name_an_unknown_store() -> None:
    app = App(Options())
    for command in ("cache:clear", "cache:prune"):
        result = await CommandTester(app).run(command, "nope")
        assert result.exit_code == 1
        assert "Unknown cache store: 'nope'" in result.output
    await app.close()
