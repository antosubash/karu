"""Contract tests exercising cache, session, and queue drivers against karu.testing.contracts."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from karu._internal.json import SecretStr
from karu.cache.database import DatabaseStore, create_cache_tables
from karu.cache.file_store import FileStore
from karu.cache.stores_local import MemoryStore
from karu.config import DatabaseConfig
from karu.db import DB, open_db
from karu.queue.database import DatabaseDriver, create_queue_tables
from karu.queue.drivers_local import MemoryDriver
from karu.schema.runner import Schema
from karu.session.database import DatabaseSessionStore, create_sessions_table
from karu.session.stores import FileSessionStore, MemorySessionStore
from karu.testing.contracts import (
    contract_cache_lock,
    contract_cache_store,
    contract_queue_driver,
    contract_session_store,
)

REDIS_URL = os.environ.get("KARU_TEST_REDIS_URL", "")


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


async def test_cache_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "cache.db")
    try:
        await create_cache_tables(Schema(db))
        store = DatabaseStore(db)
        await contract_cache_store(store)
        await contract_cache_lock(store)
    finally:
        await db.close()


@pytest.mark.skipif(not REDIS_URL, reason="KARU_TEST_REDIS_URL not set")
async def test_cache_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.redis.stores import RedisCacheStore

    client = aioredis.from_url(REDIS_URL)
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


@pytest.mark.skipif(not REDIS_URL, reason="KARU_TEST_REDIS_URL not set")
async def test_session_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.redis.stores import RedisSessionStore

    client = aioredis.from_url(REDIS_URL)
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


@pytest.mark.skipif(not REDIS_URL, reason="KARU_TEST_REDIS_URL not set")
async def test_queue_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.queue.redis_driver import RedisDriver

    client = aioredis.from_url(REDIS_URL)
    try:
        prefix = f"karu_q_contract_{uuid.uuid4().hex[:8]}:"
        await contract_queue_driver(RedisDriver(client, prefix=prefix))
    finally:
        await client.aclose()
