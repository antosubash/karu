"""Regression tests: atomic rate-limit windows, Redis pool bounds, named limiter registry."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from karu import Options, Routes
from karu._internal.json import SecretStr
from karu.auth import set_current_user
from karu.cache import DatabaseStore, FileStore, MemoryStore, create_cache_tables
from karu.cache.manager import CacheManager
from karu.config.env import Env, read_testing_env
from karu.config.models import DatabaseConfig, from_env
from karu.db import open_db
from karu.rate import Limit, RateLimitContentionError, RateLimiter, Throttle
from karu.redis import Connections, RedisCacheStore, RedisPoolTimeoutError
from karu.routing import Router
from karu.schema import Schema
from karu.testing import TestClient
from karu.testing.contracts import contract_atomic_window_counter
from karu.testing.services import require_postgres, require_redis
from karu.web import Request, Response, no_content


async def test_memory_store_atomic_window() -> None:
    await contract_atomic_window_counter(MemoryStore())


async def test_file_store_atomic_window(tmp_path: Path) -> None:
    await contract_atomic_window_counter(FileStore(tmp_path / "c"))


async def test_sqlite_store_atomic_window(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'w.db'}")))
    try:
        await create_cache_tables(Schema(db))
        await contract_atomic_window_counter(DatabaseStore(db))
    finally:
        await db.close()


@pytest.mark.integration
async def test_postgres_store_atomic_window() -> None:
    pg_url = require_postgres()
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin.exec(f'CREATE SCHEMA "{schema_name}"')
    db = open_db(DatabaseConfig(url=SecretStr(f"{pg_url}?options=-csearch_path%3D{schema_name}")))
    try:
        await create_cache_tables(Schema(db))
        await contract_atomic_window_counter(DatabaseStore(db))
    finally:
        await db.close()
        await admin.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin.close()


@pytest.mark.integration
async def test_redis_store_atomic_window() -> None:
    conns = Connections(default_url=require_redis(), max_connections=10)
    try:
        store = RedisCacheStore(conns.from_(), prefix=f"karu_t_{uuid.uuid4().hex[:8]}:")
        await contract_atomic_window_counter(store)
        await store.flush()
    finally:
        await conns.close()


async def test_window_expires_and_restarts() -> None:
    from datetime import UTC, datetime, timedelta

    from karu._internal.clock import FrozenClock

    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    store = MemoryStore(clock=clock)
    assert (await store.increment_window("k", ttl=10))[0] == 1
    assert (await store.increment_window("k", ttl=10))[0] == 2
    clock.travel(timedelta(seconds=11))
    assert (await store.increment_window("k", ttl=10))[0] == 1


class _CasOnlyStore:
    """Store with CAS but no increment_window; every Nth CAS fails to simulate contention."""

    def __init__(self, fail_first: int) -> None:
        self._inner = MemoryStore()
        self.fail_first = fail_first
        self.puts = 0

    async def get(self, key: str, default: Any = None) -> Any:
        return await self._inner.get(key, default)

    async def put(self, key: str, value: Any, ttl: float | None = None) -> bool:
        self.puts += 1
        return await self._inner.put(key, value, ttl)

    async def forget(self, key: str) -> bool:
        return await self._inner.forget(key)

    async def compare_and_swap(self, key: str, expected: Any, new: Any, ttl: Any = None) -> bool:
        if self.fail_first > 0:
            self.fail_first -= 1
            return False
        return await self._inner.compare_and_swap(key, expected, new, ttl)


async def test_cas_fallback_concurrent_hits_exact() -> None:
    limiter = RateLimiter(_CasOnlyStore(fail_first=0))
    hits = await asyncio.gather(*(limiter.hit("k", 30) for _ in range(40)))
    assert sorted(hits) == list(range(1, 41))


async def test_cas_fallback_never_blind_puts_and_fails_closed() -> None:
    store = _CasOnlyStore(fail_first=10_000)
    limiter = RateLimiter(store)
    with pytest.raises(RateLimitContentionError):
        await limiter.hit("k", 30)
    quota = await limiter.attempt("k", 5, 30)
    assert not quota.allowed
    assert store.puts == 0


async def test_attempt_admits_exactly_max_under_concurrency() -> None:
    limiter = RateLimiter(MemoryStore())
    quotas = await asyncio.gather(*(limiter.attempt("k", 90, 30) for _ in range(150)))
    assert sum(q.allowed for q in quotas) == 90


async def test_cache_manager_and_repository_expose_window() -> None:
    mgr = CacheManager({"default": MemoryStore()}, default="default")  # type: ignore[call-arg]
    limiter = RateLimiter(mgr.use())
    assert await limiter.hit("k", 30) == 1
    assert (await mgr.increment_window("k", ttl=30))[0] == 2
    assert await limiter.remaining("k", 5) == 3


@pytest.mark.integration
async def test_redis_pool_waits_instead_of_raising() -> None:
    conns = Connections(default_url=require_redis(), max_connections=2, pool_timeout=5)
    try:
        client = conns.from_()
        results = await asyncio.gather(*(client.ping() for _ in range(20)))
        assert all(results)
    finally:
        await conns.close()


@pytest.mark.integration
async def test_redis_pool_timeout_is_typed() -> None:
    conns = Connections(default_url=require_redis(), max_connections=1, pool_timeout=0.2)
    try:
        client = conns.from_()
        blocker = asyncio.create_task(client.blpop("karu_t_never_" + uuid.uuid4().hex, timeout=1))
        await asyncio.sleep(0.05)
        with pytest.raises(RedisPoolTimeoutError) as exc_info:
            await client.ping()
        assert isinstance(exc_info.value, RedisConnectionError)
        assert "REDIS_MAX_CONNECTIONS" in str(exc_info.value)
        await blocker
    finally:
        await conns.close()


def test_redis_pool_config_from_env() -> None:
    from dataclasses import replace

    from karu import App

    cfg = from_env(Env({}))
    assert (cfg.redis.max_connections, cfg.redis.pool_timeout) == (50, 5.0)
    env = Env({"REDIS_URL": "redis://localhost/0"})
    cfg = from_env(env)
    assert cfg.redis.url.get_secret_value() == "redis://localhost/0"
    assert (cfg.redis.max_connections, cfg.redis.pool_timeout) == (50, 5.0)
    assert not env.errors
    app = App(
        Options(
            env=read_testing_env(),
            configure=lambda c, _: replace(
                c, redis=replace(c.redis, max_connections=7, pool_timeout=2.5)
            ),
        )
    )
    assert (app.config.redis.max_connections, app.config.redis.pool_timeout) == (7, 2.5)


def test_connections_validate_pool_options() -> None:
    with pytest.raises(ValueError, match="max_connections"):
        Connections(max_connections=0)
    with pytest.raises(ValueError, match="pool_timeout"):
        Connections(pool_timeout=0)
    with pytest.raises(ValueError, match="pool_timeout"):
        Connections(pool_timeout=-1)


def test_named_limiter_registry_api() -> None:
    limiter = RateLimiter(MemoryStore())
    assert limiter.define("api", lambda request: Limit.per_minute(60)) is limiter
    assert limiter.has("api") and not limiter.has("nope")
    assert limiter.names() == ("api",)
    assert limiter.limiter("api") is not None
    with pytest.raises(ValueError, match="non-empty"):
        limiter.define(" ", lambda request: None)
    assert Throttle("api")._name == "api"  # positional name form
    with pytest.raises(ValueError, match="not both"):
        Throttle("api", name="x")


class _Member:
    def __init__(self, name: str) -> None:
        self.id = name


class _Nameless:
    pass


async def test_throttle_counts_signed_in_users_apart_and_guests_by_network() -> None:
    members = {"ada": _Member("ada"), "bob": _Member("bob"), "nameless": _Nameless()}

    async def sign_in(request: Request, nxt: Any) -> Response:
        set_current_user(members.get(request.headers.get("x-member", "")))
        return await nxt(request)

    async def ok(_request: Request) -> Response:
        return no_content()

    def routes(router: Router) -> None:
        router.get("/limited", ok).middleware(sign_in, Throttle(1))
        by_network = Throttle(1, prefix="network", key_fn=lambda request: request.ip_network)
        router.get("/by-network", ok).middleware(sign_in, by_network)

    async with TestClient(Options(env=read_testing_env({}), routes=Routes(web=routes))) as client:

        async def status(member: str, path: str = "/limited") -> int:
            return (await client.get(path, headers={"X-Member": member})).status_code

        assert [await status(name) for name in ("ada", "ada", "bob")] == [204, 429, 204]
        assert [await status(""), await status("")] == [204, 429]
        assert await status("nameless") == 429  # can't be told apart, so it counts as a guest
        assert await status("ada", "/by-network") == 204
        assert await status("bob", "/by-network") == 429


async def test_stacked_throttles_answer_with_the_inner_limit() -> None:
    async def ok(request: Request) -> Response:
        return no_content()

    def routes(router: Router) -> None:
        router.middleware(Throttle(9, 60), Throttle(2, 60)).group(lambda g: g.get("/", ok))

    async with TestClient(Options(env=read_testing_env(), routes=Routes(bare=routes))) as client:
        for remaining in ("1", "0"):
            headers = (await client.get("/")).assert_no_content().headers
            assert headers["x-ratelimit-limit"] == "2"
            assert headers["x-ratelimit-remaining"] == remaining
        refused = await client.get("/")
        refused.assert_status(429)
        assert refused.headers["x-ratelimit-limit"] == "2"
