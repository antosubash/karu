"""Tests for Phase 3 Slice 3-1: karu.redis, karu.cache, karu.rate, console --isolated, karu.hash."""

from __future__ import annotations

import asyncio
import hashlib
import io
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from redis.exceptions import RedisError
from rich.console import Console as RichConsole
from starlette.datastructures import Headers

from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu._internal.scope import enter_unit
from karu.cache import (
    AtomicLock,
    CacheClearCommand,
    CacheManager,
    CachePruneCommand,
    DatabaseStore,
    DiscardStore,
    FailoverStore,
    FileStore,
    LockTimeoutError,
    MemoryStore,
    create_cache_tables,
)
from karu.config.models import DatabaseConfig, HashingConfig
from karu.console import parse_params
from karu.console.command import ConsoleContext
from karu.console.runner import Console
from karu.db import DBError, open_db
from karu.hash import MAX_BCRYPT_BYTES, MAX_PASSWORD_BYTES, Hasher, PasswordRule
from karu.rate import Limit, RateLimiter, Throttle, TooManyAttemptsError
from karu.redis import Connections, RedisCacheStore, RedisSessionStore
from karu.schema import Schema
from karu.testing.services import require_postgres, require_redis
from karu.web.body import BoundedReceive
from karu.web.request import Request
from karu.web.response import text


def _make_request(ip: str, *, app: Any = None, path: str = "/test") -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
    }

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(
        scope,
        BoundedReceive(_receive, max_bytes=1024),
        headers=Headers({}),
        ip=ip,
        is_secure=False,
        host="localhost",
        app=app,
    )


async def _exercise_store_contract(store: Any, clock: FrozenClock) -> None:
    await store.flush()
    assert await store.get("missing") is None
    assert await store.get("missing", "fallback") == "fallback"

    # Put / Get / JSON round-trip / many / put_many
    assert await store.put("k1", {"a": [1, True, "x"]}, ttl=60)
    assert await store.get("k1") == {"a": [1, True, "x"]}
    assert await store.put_many({"m1": 10, "m2": "two"}, ttl=60)
    assert await store.many(["m1", "m2", "absent"]) == {"m1": 10, "m2": "two", "absent": None}

    # Add only writes when missing/expired
    assert not await store.add("k1", "other", ttl=60)
    assert await store.get("k1") == {"a": [1, True, "x"]}
    assert await store.add("only_once", "first", ttl=60)
    assert not await store.add("only_once", "second", ttl=60)
    assert await store.get("only_once") == "first"

    # CAS (including bool vs int distinction)
    assert await store.put("cas", 1, ttl=60)
    assert not await store.compare_and_swap("cas", True, 99, ttl=60)
    assert not await store.compare_and_swap("cas", 2, 99, ttl=60)
    assert await store.compare_and_swap("cas", 1, 2, ttl=60)
    assert await store.get("cas") == 2
    assert await store.compare_and_swap("cas_missing", None, "created", ttl=60)
    assert await store.get("cas_missing") == "created"

    # Increment / decrement
    assert await store.increment("counter", 2) == 2
    assert await store.increment("counter", 3) == 5
    assert await store.decrement("counter", 4) == 1

    # Touch + TTL expiry via injected clock
    assert await store.put("ephemeral", "alive", ttl=5)
    assert await store.touch("ephemeral", 10)
    assert not await store.touch("nope", 10)
    clock.travel(timedelta(seconds=6))
    assert await store.get("ephemeral") == "alive"
    clock.travel(timedelta(seconds=5))
    assert await store.get("ephemeral") is None

    # Locks: acquire, contention, wrong owner release, correct owner release, force release
    assert await store.acquire_lock("job", "owner-a", 30)
    assert not await store.acquire_lock("job", "owner-b", 30)
    assert not await store.release_lock("job", "owner-b")
    assert await store.release_lock("job", "owner-a")
    assert await store.acquire_lock("job", "owner-b", 30)
    await store.force_release_lock("job")
    assert await store.acquire_lock("job", "owner-c", 30)
    assert await store.release_lock("job", "owner-c")

    # Forget / flush / prune
    assert await store.put("bye", 123, ttl=60)
    assert await store.forget("bye")
    assert await store.get("bye") is None
    assert await store.put("short", "v", ttl=1)
    clock.travel(timedelta(seconds=2))
    await store.prune()
    assert await store.get("short") is None
    await store.flush()
    assert await store.get("k1") is None


async def test_memory_store_contract() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    await _exercise_store_contract(MemoryStore(clock=clock), clock)


async def test_file_store_contract_and_safety(tmp_path: Path) -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    store = FileStore(tmp_path, clock=clock)
    await _exercise_store_contract(store, clock)

    # SHA-256 filename verification and symlink rejection
    key = "user/profile:42"
    await store.put(key, "ok", ttl=60)
    expected_name = f"{hashlib.sha256(key.encode('utf-8')).hexdigest()}.json"
    assert (tmp_path / expected_name).exists()

    target = tmp_path / "secret.txt"
    target.write_text('{"v":"leak","e":null,"s":null}', encoding="utf-8")
    sym_key = "sym_target"
    sym_path = tmp_path / f"{hashlib.sha256(sym_key.encode('utf-8')).hexdigest()}.json"
    sym_path.symlink_to(target)
    assert await store.get(sym_key) is None


async def test_database_store_sqlite_contract() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)
        await create_cache_tables(schema)
        await _exercise_store_contract(DatabaseStore(db, clock=clock), clock)
    finally:
        await db.close()


@pytest.mark.integration
async def test_database_store_postgres_contract() -> None:
    base_pg_url = require_postgres()
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(base_pg_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')
    pg_url = f"{base_pg_url}?options=-csearch_path%3D{schema_name}"
    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
        await create_cache_tables(Schema(db))
        await _exercise_store_contract(DatabaseStore(db, clock=clock), clock)
    finally:
        await db.close()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


@pytest.mark.integration
async def test_redis_cache_and_session_stores() -> None:
    redis_url = require_redis()
    prefix = f"karu_t_{uuid.uuid4().hex[:10]}:"
    other_prefix = f"karu_other_{uuid.uuid4().hex[:10]}:"
    conns = Connections(default_url=redis_url)
    try:
        client = conns.from_()
        assert conns.names() == ("default",)
        clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
        store = RedisCacheStore(client, prefix=prefix, clock=clock)
        other = RedisCacheStore(client, prefix=other_prefix, clock=clock)

        await other.put("keep", "safe", ttl=60)
        await _exercise_store_contract(store, clock)
        # Prefix-scoped flush must never touch other prefixes!
        assert await other.get("keep") == "safe"
        await other.flush()

        # RedisSessionStore round-trip, TTL expiry, and invalidate_user_sessions
        sess = RedisSessionStore(client, prefix=f"{prefix}sess:")
        await sess.write("s1", {"role": "admin"}, lifetime=60, user_id=7)
        await sess.write("s2", {"role": "member"}, lifetime=60, user_id=7)
        await sess.write("s3", {"role": "guest"}, lifetime=60, user_id=8)
        assert await sess.read("s1") == {"role": "admin"}
        assert await sess.destroy("s2")
        assert await sess.read("s2") is None
        removed = await sess.invalidate_user_sessions(7)
        assert removed == 1
        assert await sess.read("s1") is None
        assert await sess.read("s3") == {"role": "guest"}
        await sess.write("ephemeral", {"k": 1}, lifetime=0.15)
        assert await sess.read("ephemeral") == {"k": 1}
        await asyncio.sleep(0.25)
        assert await sess.read("ephemeral") is None
        await sess.destroy("s3")

        # Named connection removal closes client cleanly
        conns.add("secondary", redis_url)
        sec_client = conns.from_("secondary")
        assert await sec_client.ping()
        assert await conns.remove("secondary")
        assert "secondary" not in conns.names()
    finally:
        client = conns.from_()
        keys = [k async for k in client.scan_iter(match=f"{prefix}*")]
        keys += [k async for k in client.scan_iter(match=f"{other_prefix}*")]
        if keys:
            await client.delete(*keys)
        await conns.close()


async def test_failover_and_discard_stores() -> None:
    class _BrokenStore:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        async def get(self, key: str, default: Any = None) -> Any:
            raise self._exc

        async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
            raise self._exc

    fb = MemoryStore()
    await fb.put("k", "from-fallback", ttl=60)
    for err in (OSError("disk full"), RedisError("conn lost"), DBError("db down")):
        fo = FailoverStore(_BrokenStore(err), fb)
        assert await fo.get("k") == "from-fallback"
        assert await fo.put("k2", 42, ttl=60)
        assert await fb.get("k2") == 42

    # CancelledError must NEVER be swallowed by FailoverStore
    fo_cancel = FailoverStore(_BrokenStore(asyncio.CancelledError()), fb)
    with pytest.raises(asyncio.CancelledError):
        await fo_cancel.get("k")

    discard = DiscardStore()
    assert await discard.put("a", 1, ttl=60)
    assert await discard.get("a", "miss") == "miss"
    assert await discard.flush() == 0
    assert await discard.prune() == 0


async def test_flexible_single_flight_and_swr() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    mgr = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    calls = 0

    async def slow_factory() -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.04)
        return f"val-{calls}"

    # Concurrent misses coalesce into ONE factory call
    results = await asyncio.gather(
        *(mgr.flexible("hot", 10.0, 20.0, slow_factory) for _ in range(8))
    )
    assert calls == 1
    assert results == ["val-1"] * 8

    # Fresh window serves cached value without recomputing
    clock.travel(timedelta(seconds=5))
    assert await mgr.flexible("hot", 10.0, 20.0, slow_factory) == "val-1"
    assert calls == 1

    # Stale window returns stale immediately AND schedules one background refresh
    clock.travel(timedelta(seconds=10))
    val = await mgr.flexible("hot", 10.0, 20.0, slow_factory)
    assert val == "val-1"
    await mgr.close()
    assert calls == 2
    assert await mgr.flexible("hot", 10.0, 20.0, slow_factory) == "val-2"

    # Past stale_at misses and coalesces again
    clock.travel(timedelta(seconds=40))
    results2 = await asyncio.gather(
        *(mgr.flexible("hot", 10.0, 20.0, slow_factory) for _ in range(4))
    )
    assert calls == 3
    assert results2 == ["val-3"] * 4
    await mgr.close()


async def test_memo_lru_invalidation_and_scope_isolation() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    mgr = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    memo = mgr.memo(max_entries=3)

    class _DummyApp:
        def __init__(self) -> None:
            self.clock = clock

    async with enter_unit(_DummyApp()):
        await mgr.put_many({"a": 1, "b": 2, "c": 3, "d": 4}, ttl=60)
        assert await memo.get("a") == 1
        assert await memo.get("b") == 2
        assert await memo.get("c") == 3
        # Touch 'a' so 'b' becomes LRU
        assert await memo.get("a") == 1
        assert await memo.get("d") == 4  # evicts 'b'

        # Mutate underlying store directly to verify which keys remain memoized
        await mgr.put("a", 100, ttl=60)
        await mgr.put("b", 200, ttl=60)
        assert await memo.get("a") == 1  # still memoized!
        assert await memo.get("b") == 200  # evicted earlier, refetched!

        # Write invalidation through memo
        assert await memo.put("a", 101, ttl=60)
        assert await memo.get("a") == 101
        assert await memo.forget("a")
        assert await memo.get("a") is None

    # Fresh UnitScope sees updated store value immediately
    async with enter_unit(_DummyApp()):
        await mgr.put("x", "fresh", ttl=60)
        assert await memo.get("x") == "fresh"

    await mgr.close()


async def test_atomic_lock_contention_and_timeout() -> None:
    store = MemoryStore()
    lock1 = AtomicLock(store, "res", seconds=10.0)
    lock2 = AtomicLock(store, "res", seconds=10.0)
    async with lock1:
        assert not await lock2.acquire()
        with pytest.raises(LockTimeoutError):
            await lock2.block(timeout=0.05, poll_interval=0.01)
    assert await lock2.acquire()
    assert await lock2.release()


async def test_cache_commands() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    mgr = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    await mgr.put("old", "v", ttl=1)
    await mgr.put("live", "v", ttl=60)
    clock.travel(timedelta(seconds=2))

    class _App:
        cache = mgr

    buf = io.StringIO()
    ctx = ConsoleContext(
        app=_App(),
        console=RichConsole(file=buf, no_color=True),
        params=parse_params(CachePruneCommand()),
    )
    assert await CachePruneCommand().handle(ctx) == 0
    assert await mgr.get("live") == "v"
    assert await CacheClearCommand().handle(ctx) == 0
    assert await mgr.get("live") is None
    await mgr.close()


async def test_rate_limiter_and_throttle_middleware() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    limiter = RateLimiter(MemoryStore(clock=clock), clock=clock)

    assert Limit.per_second(5).decay_seconds == 1.0
    assert Limit.per_minute(10).decay_seconds == 60.0
    assert Limit.per_hour(100).decay_seconds == 3600.0
    assert Limit.per_day(1000).decay_seconds == 86400.0

    q1 = await limiter.attempt("user:1", 2, 10.0)
    assert q1.allowed and q1.remaining == 1
    assert await limiter.remaining("user:1", 2) == 1
    q2 = await limiter.attempt("user:1", 2, 10.0)
    assert q2.allowed and q2.remaining == 0
    q3 = await limiter.attempt("user:1", 2, 10.0)
    assert not q3.allowed and q3.retry_after == pytest.approx(10.0)
    assert await limiter.available_in("user:1") == pytest.approx(10.0)

    clock.travel(timedelta(seconds=11))
    assert (await limiter.check("user:1", 2, 10.0)).allowed
    await limiter.hit("user:1", 10.0)
    await limiter.clear("user:1")
    assert await limiter.remaining("user:1", 2) == 2

    # Throttle middleware groups IPv6 addresses by /64
    throttle = Throttle(max_attempts=2, decay_seconds=30.0, limiter=limiter)

    async def ok_next(_r: Request) -> Any:
        return text("ok")

    r1 = await throttle.handle(_make_request("2001:db8:abcd:0012::1"), ok_next)
    assert r1.headers["x-ratelimit-limit"] == "2"
    assert r1.headers["x-ratelimit-remaining"] == "1"
    r2 = await throttle.handle(_make_request("2001:db8:abcd:0012::99"), ok_next)
    assert r2.headers["x-ratelimit-remaining"] == "0"
    with pytest.raises(TooManyAttemptsError) as exc_info:
        await throttle.handle(_make_request("2001:db8:abcd:0012::ff"), ok_next)
    assert exc_info.value.status_code == 429
    assert int(exc_info.value.headers["Retry-After"]) >= 1

    # Different /64 subnet is independent
    r_other = await throttle.handle(_make_request("2001:db8:abcd:0013::1"), ok_next)
    assert r_other.status == 200


async def test_console_isolated_flag_and_protocol() -> None:
    mgr = CacheManager({"default": MemoryStore()})

    class _App:
        cache = mgr
        config = type("Cfg", (), {"app": type("A", (), {"env": "testing"})()})()

        async def __aenter__(self) -> _App:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    runs = 0
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowIsolatedCommand:
        name = "sync:data"
        description = "Slow isolated command"

        def isolation_lock_name(self, c: ConsoleContext) -> str:
            return "custom:sync"

        def isolation_expires_after(self) -> float:
            return 60.0

        async def handle(self, c: ConsoleContext) -> int:
            nonlocal runs
            runs += 1
            started.set()
            await release.wait()
            return 0

    buf = io.StringIO()
    cli = Console(
        _App(),
        commands=[_SlowIsolatedCommand()],
        console=RichConsole(file=buf, no_color=True),
        defaults=[],
    )

    first = asyncio.create_task(cli.arun(["sync:data", "--isolated"], enter_app=False))
    await started.wait()
    assert await cli.arun(["sync:data", "--isolated"], enter_app=False) == 0
    assert await cli.arun(["sync:data", "--isolated=42"], enter_app=False) == 42
    release.set()
    assert await first == 0
    assert runs == 1

    # After completion, lock is released and command runs again
    release.set()
    assert await cli.arun(["sync:data", "--isolated"], enter_app=False) == 0
    assert runs == 2
    await mgr.close()


async def test_hasher_argon2_bcrypt_cap_bounded_and_password_rule() -> None:
    cfg = HashingConfig(driver="argon2id", max_concurrency=2, time_cost=1, memory_cost=8192)
    hasher = Hasher(cfg, bcrypt_rounds=4)
    try:
        hashed = await hasher.make("correct-horse-battery")
        assert hashed.startswith("$argon2id$")
        assert await hasher.check("correct-horse-battery", hashed)
        assert not await hasher.check("wrong-password", hashed)
        assert not hasher.needs_rehash(hashed)

        # Parameter drift triggers rehash
        stronger = Hasher(
            HashingConfig(driver="argon2id", max_concurrency=1, time_cost=2, memory_cost=8192)
        )
        try:
            assert stronger.needs_rehash(hashed)
        finally:
            stronger.close()

        # 1024-byte cap enforced on make() and short-circuited on check()
        too_long = "x" * (MAX_PASSWORD_BYTES + 1)
        with pytest.raises(ValueError, match="1024"):
            await hasher.make(too_long)
        assert hasher._executor is not None
        assert not await hasher.check(too_long, hashed)

        # dummy_check succeeds silently
        await hasher.dummy_check()

        # Bounded ThreadPoolExecutor max_workers check
        assert hasher._executor._max_workers == 2
    finally:
        hasher.close()

    # Check on over-limit password never spawns an executor
    fresh = Hasher(cfg)
    try:
        assert not await fresh.check("a" * (MAX_PASSWORD_BYTES + 1), "$argon2id$fake")
        assert fresh._executor is None
    finally:
        fresh.close()

    # bcrypt driver make / check / cross-verify / 72-byte cap / rehash
    bcfg = HashingConfig(driver="bcrypt", max_concurrency=2)
    bhasher = Hasher(bcfg, bcrypt_rounds=4)
    try:
        bhash = await bhasher.make("s3cr3t!")
        assert bhash.startswith("$2b$04$")
        assert await bhasher.check("s3cr3t!", bhash)
        assert not await bhasher.check("nope", bhash)
        assert not bhasher.needs_rehash(bhash)
        assert bhasher.needs_rehash("$argon2id$v=19$m=8192,t=1,p=1$abc$def")
        with pytest.raises(ValueError, match="72"):
            await bhasher.make("b" * (MAX_BCRYPT_BYTES + 1))
        assert not await bhasher.check("b" * (MAX_BCRYPT_BYTES + 1), bhash)
        assert Hasher(bcfg, bcrypt_rounds=5).needs_rehash(bhash)
    finally:
        bhasher.close()

    # PasswordRule validation
    rule = PasswordRule().min(8).max(20).letters().mixed_case().numbers().symbols()
    assert rule.validate("Ab1!good") == []
    errs = rule.validate("short")
    assert len(errs) >= 4
    assert len(PasswordRule().max(5).validate("toolong")) == 1


async def test_flexible_waiters_survive_a_cancelled_caller() -> None:
    repo = CacheManager()
    started = asyncio.Event()
    calls = 0

    async def slow() -> int:
        nonlocal calls
        calls += 1
        started.set()
        await asyncio.sleep(0.02)
        return calls

    first = asyncio.create_task(repo.flexible("k", 10, 10, slow))
    await started.wait()
    waiters = [asyncio.create_task(repo.flexible("k", 10, 10, slow)) for _ in range(3)]
    await asyncio.sleep(0)
    first.cancel()
    waiters[1].cancel()  # a cancelled waiter must not affect the others either
    done = await asyncio.gather(first, *waiters, return_exceptions=True)
    assert isinstance(done[0], asyncio.CancelledError)
    assert isinstance(done[2], asyncio.CancelledError)
    assert [done[1], done[3]] == [2, 2]
    assert calls == 2


async def test_flexible_shares_a_cancellation_that_comes_from_the_factory() -> None:
    repo = CacheManager()
    calls = 0

    async def upstream_cancelled() -> int:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        raise asyncio.CancelledError

    done = await asyncio.gather(
        *(repo.flexible("k", 10, 10, upstream_cancelled) for _ in range(5)), return_exceptions=True
    )
    assert all(isinstance(x, asyncio.CancelledError) for x in done)
    assert calls == 1


async def test_flexible_takes_over_from_a_refresh_that_is_still_cleaning_up() -> None:
    repo = CacheManager().register("other", MemoryStore())
    abandoned: asyncio.Future[object] = asyncio.get_running_loop().create_future()
    abandoned.cancel()
    repo._inflight["k"] = abandoned
    async with asyncio.timeout(1):
        assert await repo.flexible("k", 10, 10, lambda: 7) == 7
