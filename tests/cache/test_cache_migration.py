"""Tests for karu.cache.cache_migration() helper."""

from __future__ import annotations

from karu import Options
from karu.cache import DatabaseStore, cache_migration
from karu.config import read_testing_env
from karu.schema import Schema
from karu.testing import TestClient


async def test_cache_migration_creates_cache_tables() -> None:
    opts = Options(env=read_testing_env(), migrations=(cache_migration(),))
    async with TestClient(opts) as client, client.refresh_database():
        schema = Schema(client.app.db)
        assert await schema.has_table("cache")
        assert await schema.has_table("cache_locks")

        store = DatabaseStore(client.app.db)
        await store.put("greeting", "hello", ttl=60.0)
        assert await store.get("greeting") == "hello"
