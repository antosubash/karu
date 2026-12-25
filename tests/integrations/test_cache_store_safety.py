"""Regression tests: cache stores under concurrency, odd values and shared use."""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
import shutil
import threading
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import MISSING

from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.cache import (
    DatabaseStore,
    FailoverStore,
    FileStore,
    MemoryStore,
    Repository,
    create_cache_tables,
)
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.redis import Connections, RedisCacheStore
from karu.schema import Schema
from karu.testing.contracts import contract_atomic_window_counter, contract_cache_store
from karu.testing.services import require_redis

STORES = (
    "memory",
    "file",
    "sqlite",
    pytest.param("postgres", marks=pytest.mark.integration),
    pytest.param("redis", marks=pytest.mark.integration),
)


@pytest.fixture(params=STORES)
async def store(
    request: pytest.FixtureRequest, tmp_path: Path, new_pg_schema: Any
) -> AsyncGenerator[Any]:
    async with contextlib.AsyncExitStack() as stack:
        if request.param == "memory":
            yield MemoryStore()
        elif request.param == "file":
            yield FileStore(tmp_path)
        elif request.param == "redis":
            conns = Connections(default_url=require_redis())
            stack.push_async_callback(conns.close)
            redis_store = RedisCacheStore(conns.from_(), prefix=f"karu_t_{uuid.uuid4().hex}:")
            stack.push_async_callback(redis_store.flush)
            yield redis_store
        else:
            url = f"sqlite+aiosqlite:///{tmp_path / 'cache.db'}"
            if request.param == "postgres":
                url = await stack.enter_async_context(new_pg_schema())
            db = open_db(DatabaseConfig(url=SecretStr(url)))
            stack.push_async_callback(db.close)
            await create_cache_tables(Schema(db))
            yield DatabaseStore(db)


async def test_contract_on_every_store(store: Any) -> None:
    await contract_cache_store(store)
    await contract_atomic_window_counter(store, concurrency=20)


async def test_concurrent_changes_are_not_lost(store: Any) -> None:
    await asyncio.gather(*(store.increment("n") for _ in range(20)))
    assert await store.get("n") == 20
    assert all(await asyncio.gather(*(store.touch("n", 60) for _ in range(20))))
    added = await asyncio.gather(*(store.add("once", i, 60) for i in range(20)))
    assert added.count(True) == 1
    swapped = await asyncio.gather(
        *(store.compare_and_swap("n", 20, f"winner-{i}", 60) for i in range(20))
    )
    assert swapped.count(True) == 1


async def test_pull_gives_a_value_to_one_caller(store: Any) -> None:
    repo = Repository(store)
    await repo.put("token", "secret", 60)
    pulled = await asyncio.gather(*(repo.pull("token") for _ in range(10)))
    assert sorted(pulled, key=str) == [None] * 9 + ["secret"]


async def test_pull_does_not_delete_a_newer_value(store: Any) -> None:
    async def pull_then_replace() -> list[Any]:
        got = []
        for i in range(20):
            got.append(await store.pull("t"))
            await store.put("t", i, 60)
        return got

    await store.put("t", "first", 60)
    pulled = [
        v for got in await asyncio.gather(pull_then_replace(), pull_then_replace()) for v in got
    ]
    assert pulled.count("first") == 1
    assert await store.get("t") == 19
    assert await store.pull("t") == 19
    assert await store.pull("t", "gone") == "gone"
    assert not await store.forget("t")
    assert await store.add("t", "again", 60)


async def test_concurrent_put_many_in_different_orders(store: Any) -> None:
    keys = [f"k{i}" for i in range(200)]
    forward, backward = dict.fromkeys(keys, 1), dict.fromkeys(reversed(keys), 1)
    for _ in range(10):
        await asyncio.gather(*(store.put_many(v, 60) for v in (forward, backward) * 2))
    assert await store.many(keys) == forward


async def test_many_reads_long_key_lists(store: Any) -> None:
    await store.put_many({"k0": 0, "k1200": 1200}, 60)
    found = await store.many([f"k{i}" for i in range(1500)])
    assert len(found) == 1500
    assert {k: v for k, v in found.items() if v is not None} == {"k0": 0, "k1200": 1200}


async def test_unset_and_null_values_stay_readable(store: Any) -> None:
    await store.put("unset", MISSING, 60)
    assert await store.get("unset", "miss") is None
    assert await store.increment("unset", 2) == 2


async def test_increment_window_replaces_a_value_that_is_no_window(store: Any) -> None:
    for value in (5, "a\0b", {"count": None}, []):
        await store.put("w", value, 60)
        count, _ = await store.increment_window("w", ttl=30)
        assert count == 1
    assert (await store.increment_window("w", ttl=30))[0] == 2


async def test_keys_and_locks_longer_than_a_column(store: Any) -> None:
    first, second = "k" * 400 + "1", "k" * 400 + "2"
    await store.put_many({first: 1, second: 2}, 60)
    assert await store.many([first, second, "absent"]) == {first: 1, second: 2, "absent": None}
    assert await store.increment(first) == 2
    assert await store.forget(first)
    assert await store.get(second) == 2
    assert await store.acquire_lock(first, "a", 60)
    assert not await store.acquire_lock(first, "b", 60)
    assert await store.acquire_lock(second, "b", 60)
    assert await store.release_lock(first, "a")


@pytest.mark.integration
async def test_unreadable_redis_entry_is_a_miss() -> None:
    conns = Connections(default_url=require_redis())
    client = conns.from_()
    store = RedisCacheStore(client, prefix=f"karu_t_{uuid.uuid4().hex}:")
    try:
        await client.set(store._k("bad"), b"garbage")
        assert await store.get("bad", "miss") == "miss"
        assert await store.many(["bad"]) == {"bad": None}
        assert await store.add("bad", "good", 60)
        assert await store.get("bad") == "good"
        await client.set(store._k("bad"), b"garbage")
        assert await store.increment("bad") == 1
        await client.set(store._k("old"), b'{"e":null,"s":null,"v":5}')  # as 0.1.0 wrote it
        assert await store.touch("old", 60)
        assert await client.pttl(store._k("old")) > 0
        assert await store.get("old") == 5
    finally:
        await store.flush()
        await conns.close()


def _contend(root: str, results: Any) -> None:
    async def work() -> tuple[int, int, int]:
        store = FileStore(root)
        won = 0
        for i in range(150):
            await store.increment("counter")
            won += await store.add(f"slot-{i}", True, 60)
        overlaps = 0
        marker = Path(root) / "marker"
        for i in range(150):
            # A lock that expires at once makes the next owner take over an expired file.
            owner = f"{multiprocessing.current_process().pid}-{i}"
            if not await store.acquire_lock("job", owner, 30):
                continue
            try:
                marker.touch(exist_ok=False)
                marker.unlink()
            except (FileExistsError, FileNotFoundError):
                overlaps += 1
            await store.release_lock("job", owner)
            await store.prune()
        return 150, won, overlaps

    results.put(asyncio.run(work()))


def test_file_store_shared_by_processes(tmp_path: Path) -> None:
    ctx = multiprocessing.get_context("spawn")
    results = ctx.Queue()
    workers = [ctx.Process(target=_contend, args=(str(tmp_path), results)) for _ in range(4)]
    for worker in workers:
        worker.start()
    totals = [results.get(timeout=60) for _ in workers]
    for worker in workers:
        worker.join()
    assert sum(won for _, won, _ in totals) == 150
    assert sum(overlaps for *_, overlaps in totals) == 0
    assert asyncio.run(FileStore(tmp_path).get("counter")) == sum(done for done, *_ in totals)


def test_file_store_works_when_another_user_made_its_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".lock").touch()
    real_open = os.open

    def deny_writing(path: Any, flags: int, *args: Any) -> int:
        if Path(path).name == ".lock" and flags & os.O_RDWR:
            raise PermissionError(path)
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", deny_writing)
    assert asyncio.run(FileStore(tmp_path).acquire_lock("job", "a", 60))


async def test_file_store_survives_a_deleted_directory(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    store = FileStore(root)
    for use in (store.forget("x"), store.release_lock("x", "o"), store.put("x", 1)):
        if root.exists():
            shutil.rmtree(root)
        await use
    assert await store.get("x") == 1


async def test_file_store_flush_does_not_read_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FileStore(tmp_path)
    await store.put("x", 1)

    def unreadable(path: Path) -> bytes:
        raise PermissionError(path)

    monkeypatch.setattr("karu.cache.file_store.read_nofollow", unreadable)
    assert await store.flush() == 1


async def test_memory_store_drops_expired_entries_as_it_is_written() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    store = MemoryStore(clock=clock)
    await store.put("keep", 1)
    for i in range(5000):
        await store.increment_window(f"login:{i}", ttl=1)
        await store.acquire_lock(f"lock:{i}", "o", 1)
        clock.travel(timedelta(seconds=0.1))
    assert len(store._data) + len(store._locks) < 2000
    assert await store.get("keep") == 1


async def test_pull_works_on_custom_stores_without_it() -> None:
    class Custom:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {"k": 1}

        async def get(self, key: str, default: Any = None) -> Any:
            return self.data.get(key, default)

        async def forget(self, key: str) -> bool:
            return self.data.pop(key, None) is not None

    for custom in (Custom(), FailoverStore(Custom(), MemoryStore())):
        assert await Repository(custom).pull("k") == 1
        assert await Repository(custom).pull("k", "gone") == "gone"


async def test_failover_store_keeps_locks_on_the_primary() -> None:
    class Down(MemoryStore):
        async def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
            raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        await FailoverStore(Down(), MemoryStore()).acquire_lock("job", "b", 60)
    moved = FailoverStore(Down(), MemoryStore(), failover_locks=True)
    assert await moved.acquire_lock("job", "b", 60)


async def test_redis_connections_refuse_a_change_while_open() -> None:
    conns = Connections(default_url="redis://localhost/0")
    conns.add("default", "redis://localhost/1")  # not used yet, so it can change
    client = conns.from_()
    conns.add("default", "redis://localhost/1")
    with pytest.raises(ValueError, match="already open"):
        conns.add("default", "redis://localhost/2")
    assert conns.from_() is client
    await conns.remove("default")
    conns.add("default", "redis://localhost/2")
    assert conns.from_() is not client
    await conns.close()


async def test_redis_connections_close_all_when_one_fails() -> None:
    class Client:
        def __init__(self, *, fails: bool) -> None:
            self.fails, self.closed = fails, False

        async def aclose(self) -> None:
            if self.fails:
                raise ConnectionError("gone")
            self.closed = True

    conns = Connections()
    broken, healthy = Client(fails=True), Client(fails=False)
    conns._clients = {"a": broken, "b": healthy}
    with pytest.raises(ExceptionGroup) as caught:
        await conns.close()
    assert caught.group_contains(ConnectionError)
    assert healthy.closed


@pytest.mark.parametrize("clean", [FileStore.flush, FileStore.prune])
async def test_cleaning_a_file_cache_lets_others_go_on(
    tmp_path: Path, clean: Callable[[FileStore], Awaitable[int]]
) -> None:
    store = FileStore(tmp_path)
    for number in range(3):
        await store.put(str(number), number, ttl=0.001)
    await asyncio.sleep(0.01)
    entered, leave = threading.Event(), threading.Event()
    remove = Path.unlink

    def slow(path: Path, *args: Any, **options: Any) -> None:
        entered.set()
        assert leave.wait(5), "the event loop was blocked"
        remove(path, *args, **options)

    with patch.object(Path, "unlink", slow):
        cleaning = asyncio.ensure_future(clean(store))
        while not entered.is_set():
            await asyncio.sleep(0)
        leave.set()
        assert await cleaning == 3
