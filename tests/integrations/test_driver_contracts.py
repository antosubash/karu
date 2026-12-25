"""Contract tests exercising cache, session, and queue drivers against karu.testing.contracts."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import uuid
from pathlib import Path
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.cache.database import DatabaseStore, create_cache_tables
from karu.cache.file_store import FileStore
from karu.cache.stores_extra import FailoverStore
from karu.cache.stores_local import MemoryStore
from karu.config import DatabaseConfig, HashingConfig
from karu.db import DB, open_db
from karu.hash.hasher import Hasher
from karu.mail.transports import LogTransport, MemoryTransport
from karu.queue import JobEnvelope
from karu.queue.contracts import now_ts
from karu.queue.database import DatabaseDriver, create_queue_tables
from karu.queue.drivers_local import MemoryDriver
from karu.schema.runner import Schema
from karu.session.database import DatabaseSessionStore, create_sessions_table
from karu.session.stores import FileSessionStore, MemorySessionStore
from karu.testing import require_postgres, require_redis
from karu.testing.contracts import (
    contract_cache_lock,
    contract_cache_store,
    contract_hasher,
    contract_mail_transport,
    contract_queue_driver,
    contract_session_store,
)


def _open_sqlite(tmp_path: Path, name: str) -> DB:
    return open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / name}")))


# --- Cache store & lock contracts ---


async def test_cache_contract_memory() -> None:
    store = MemoryStore()
    await contract_cache_store(store)
    await contract_cache_lock(store)


async def test_cache_contract_file(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "cache")
    await contract_cache_store(store)
    await contract_cache_lock(store)


class _FailingCacheStore:
    """Primary cache store that always raises OSError to exercise FailoverStore fallback."""

    def __getattr__(self, _name: str) -> Any:
        async def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("primary cache unavailable")

        return _boom


async def test_cache_contract_failover() -> None:
    healthy = FailoverStore(MemoryStore(), MemoryStore())
    await contract_cache_store(healthy)
    await contract_cache_lock(healthy)

    degraded = FailoverStore(_FailingCacheStore(), MemoryStore(), failover_locks=True)
    await contract_cache_store(degraded)
    await contract_cache_lock(degraded)


async def test_cache_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "cache.db")
    try:
        await create_cache_tables(Schema(db))
        store = DatabaseStore(db)
        await contract_cache_store(store)
        await contract_cache_lock(store)
    finally:
        await db.close()


async def test_cache_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.redis.stores import RedisCacheStore

    client = aioredis.from_url(require_redis())
    try:
        prefix = f"karu_contract_{uuid.uuid4().hex[:8]}:"
        store = RedisCacheStore(client, prefix=prefix)
        await contract_cache_store(store, prefix=f"{prefix}c:")
        await contract_cache_lock(store, prefix=f"{prefix}l:")
    finally:
        await client.aclose()


# --- Session store contracts ---


async def test_session_contract_memory() -> None:
    await contract_session_store(MemorySessionStore())


async def test_session_contract_file(tmp_path: Path) -> None:
    await contract_session_store(FileSessionStore(tmp_path / "sessions"))


async def test_session_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "sessions.db")
    try:
        await create_sessions_table(Schema(db))
        await contract_session_store(DatabaseSessionStore(db))
    finally:
        await db.close()


async def test_session_contract_postgres() -> None:
    db = open_db(DatabaseConfig(url=SecretStr(require_postgres())))
    table = f"sessions_{uuid.uuid4().hex[:8]}"
    try:
        await create_sessions_table(Schema(db), table=table)
        await contract_session_store(DatabaseSessionStore(db, table=table))
        await Schema(db).drop(table)
    finally:
        await db.close()


async def test_session_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.redis.stores import RedisSessionStore

    client = aioredis.from_url(require_redis())
    try:
        prefix = f"karu_sess_contract_{uuid.uuid4().hex[:8]}:"
        await contract_session_store(RedisSessionStore(client, prefix=prefix))
    finally:
        await client.aclose()


# --- Queue driver contracts ---


async def test_queue_contract_memory() -> None:
    await contract_queue_driver(MemoryDriver())


async def test_queue_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "queue.db")
    try:
        await create_queue_tables(Schema(db))
        await contract_queue_driver(DatabaseDriver(db))
    finally:
        await db.close()


async def test_queue_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.queue.redis_driver import RedisDriver

    client = aioredis.from_url(require_redis())
    try:
        prefix = f"karu_q_contract_{uuid.uuid4().hex[:8]}:"
        await contract_queue_driver(RedisDriver(client, prefix=prefix))
        driver = RedisDriver(client, prefix=prefix)
        assert await driver.waiting_since() == {}
        assert await client.smembers(f"{prefix}queue_names") == set()  # empty queues are forgotten
        await driver.push(JobEnvelope(id="1", job_name="broken", payload={}))
        await driver.push(JobEnvelope(id="2", job_name="done", payload={}))
        await driver.push(JobEnvelope(id="3", job_name="waits", payload={}, available_at=1.5))
        await client.set(f"{prefix}payload:1", "{")
        await client.delete(f"{prefix}payload:2")
        assert await driver.waiting_since() == {"default": 1.5}
        await driver.clear()
    finally:
        await client.aclose()


async def _check_lapsed_jobs(driver: Any) -> None:
    """Check that jobs of dead workers wait from the lapse, on a driver that waits 0.2 seconds."""
    for name in ("one", "two"):
        await driver.push(JobEnvelope(id=name, job_name=name, payload={}, available_at=1.0))
    assert await driver.waiting_since() == {"default": 1.0}
    earliest = now_ts() + 0.2
    for _job in range(2):
        assert await driver.pop(["default"])
    latest = now_ts() + 0.2
    assert await driver.waiting_since() == {}
    await asyncio.sleep(0.25)
    assert earliest <= (await driver.waiting_since())["default"] <= latest
    assert await driver.pop(["default"])  # which takes back both, and leaves one
    assert earliest <= (await driver.waiting_since())["default"] <= latest


async def test_lapsed_jobs_memory() -> None:
    await _check_lapsed_jobs(MemoryDriver(retry_after=0.2))


async def test_lapsed_jobs_database(db_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await create_queue_tables(Schema(db))
        await _check_lapsed_jobs(DatabaseDriver(db, retry_after=0.2))
    finally:
        await db.close()


async def test_lapsed_jobs_redis() -> None:
    import redis.asyncio as aioredis

    from karu.queue.redis_driver import RedisDriver

    client = aioredis.from_url(require_redis())
    driver = RedisDriver(client, prefix=f"karu_q_{uuid.uuid4().hex[:8]}:", retry_after=0.2)
    try:
        await _check_lapsed_jobs(driver)
    finally:
        await driver.clear()
        await client.aclose()


# --- Mail transport contracts ---


async def test_mail_contract_memory() -> None:
    transport = MemoryTransport()
    await contract_mail_transport(transport, inspect_sent=lambda: transport.messages)


async def test_mail_contract_log(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("karu.mail.contract_test")
    transport = LogTransport(logger=logger)
    with caplog.at_level(logging.INFO, logger="karu.mail.contract_test"):
        await contract_mail_transport(transport)
    assert any("Contract Plain" in rec.message for rec in caplog.records)
    assert any("Contract Rich" in rec.message for rec in caplog.records)


# --- Password hasher contracts ---


async def test_hasher_contract_argon2id() -> None:
    hasher = Hasher(HashingConfig(driver="argon2id", time_cost=1, memory_cost=8192, parallelism=1))
    try:
        await contract_hasher(hasher)
    finally:
        hasher.close()


async def test_hasher_contract_bcrypt() -> None:
    if importlib.util.find_spec("bcrypt") is None:
        pytest.skip("optional bcrypt extra not installed")
    hasher = Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=4))
    try:
        await contract_hasher(hasher)
    finally:
        hasher.close()
