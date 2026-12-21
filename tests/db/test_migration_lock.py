"""Tests for migration concurrency locking in ``karu.migrate.Migrator``."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from karu import Options
from karu._internal.errors import KaruError
from karu._internal.json import SecretStr
from karu.cache.manager import CacheManager
from karu.config import DatabaseConfig
from karu.db import DB, open_db
from karu.migrate import Migration, MigrationLockError, Migrator
from karu.schema.runner import Schema
from karu.testing import TestClient


def _open_sqlite(tmp_path: Path, name: str) -> DB:
    return open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / name}")))


async def test_migrator_raises_migration_lock_error_when_lock_held(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "locked.db")
    cache = CacheManager()
    try:

        async def _up(s: Schema) -> None:
            await s.create("items", lambda t: (t.id(),))

        migrator = Migrator(db, [Migration("0001_items", _up)])
        held = cache.lock("karu:migrate:migrations", seconds=30.0)
        assert await held.acquire() is True
        try:
            with pytest.raises(MigrationLockError) as exc_info:
                await migrator.run(lock=cache, lock_timeout=0.05)
            assert isinstance(exc_info.value, KaruError)
        finally:
            await held.release()

        ran = await migrator.run(lock=cache, lock_timeout=1.0)
        assert ran == ["0001_items"]
    finally:
        await db.close()


async def test_migrator_serializes_concurrent_runs_with_cache_lock(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "concurrent.db")
    cache = CacheManager()
    entered = asyncio.Event()
    allow_finish = asyncio.Event()
    calls = 0

    try:

        async def _slow_up(s: Schema) -> None:
            nonlocal calls
            calls += 1
            entered.set()
            await allow_finish.wait()
            await s.create("widgets", lambda t: (t.id(),))

        m1 = Migrator(db, [Migration("0001_widgets", _slow_up)])
        m2 = Migrator(db, [Migration("0001_widgets", _slow_up)])

        t1 = asyncio.create_task(m1.run(lock=cache, lock_timeout=5.0))
        await entered.wait()
        t2 = asyncio.create_task(m2.run(lock=cache, lock_timeout=5.0))
        await asyncio.sleep(0.05)
        allow_finish.set()

        r1, r2 = await asyncio.gather(t1, t2)
        assert calls == 1
        assert sorted([r1, r2]) == [[], ["0001_widgets"]]
    finally:
        await db.close()


async def test_migrator_releases_lock_on_migration_failure(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "failure.db")
    cache = CacheManager()
    should_fail = True

    try:

        async def _flaky_up(s: Schema) -> None:
            if should_fail:
                raise RuntimeError("boom during migration")
            await s.create("recovered", lambda t: (t.id(),))

        migrator = Migrator(db, [Migration("0001_recovered", _flaky_up)])
        with pytest.raises(RuntimeError, match="boom during migration"):
            await migrator.run(lock=cache, lock_timeout=1.0)

        should_fail = False
        ran = await migrator.run(lock=cache, lock_timeout=0.2)
        assert ran == ["0001_recovered"]
    finally:
        await db.close()


async def test_migrate_command_uses_app_cache_lock() -> None:
    async def _up(s: Schema) -> None:
        await s.create("cmd_items", lambda t: (t.id(),))

    opts = Options(migrations=[Migration("0001_cmd_items", _up)])
    async with TestClient(opts) as client:
        res = await client.command().run("migrate")
        assert res.exit_code == 0
        assert "Migrated: 0001_cmd_items" in res.output
