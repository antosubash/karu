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


async def test_migrate_and_fresh_succeed_with_database_cache_driver(tmp_path: Path) -> None:
    from karu.config import Env

    async def _up(s: Schema) -> None:
        await s.create("db_cache_items", lambda t: (t.id(),))

    opts = Options(
        env=Env(
            {
                "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'db_cache.db'}",
                "CACHE_DRIVER": "database",
            }
        ),
        migrations=[Migration("0001_db_cache_items", _up)],
    )
    async with TestClient(opts) as client:
        res = await client.command().run("migrate")
        assert res.exit_code == 0, res.output
        assert "Migrated: 0001_db_cache_items" in res.output

        fresh = await client.command().run("migrate:fresh", "--force")
        assert fresh.exit_code == 0, fresh.output
        assert "Migrated: 0001_db_cache_items" in fresh.output


def test_migration_lock_selection_helper() -> None:
    from types import SimpleNamespace

    from karu.migrate.commands import _migration_lock

    sentinel_cache = object()
    for driver in ("memory", "file", "database", "redis"):
        pg_app = SimpleNamespace(
            db=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
            config=SimpleNamespace(cache=SimpleNamespace(driver=driver)),
            cache=sentinel_cache,
        )
        assert _migration_lock(pg_app) is None

    sqlite_db_cache = SimpleNamespace(
        db=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        config=SimpleNamespace(cache=SimpleNamespace(driver="database")),
        cache=sentinel_cache,
    )
    assert _migration_lock(sqlite_db_cache) is None

    sqlite_mem_cache = SimpleNamespace(
        db=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        config=SimpleNamespace(cache=SimpleNamespace(driver="memory")),
        cache=sentinel_cache,
    )
    assert _migration_lock(sqlite_mem_cache) is sentinel_cache


async def test_postgresql_advisory_lock_uses_autocommit_and_invalidates_on_unlock_error() -> None:
    import contextlib
    from types import SimpleNamespace
    from typing import cast

    from karu.migrate.migration import _acquire_migration_lock

    executed: list[str] = []
    isolation_levels: list[str] = []
    invalidated = False
    fail_unlock = False

    class _FakeResult:
        def __init__(self, val: bool) -> None:
            self._val = val

        def scalar(self) -> bool:
            return self._val

    class _FakeConn:
        async def execution_options(self, **kwargs: object) -> _FakeConn:
            isolation_levels.append(str(kwargs.get("isolation_level")))
            return self

        async def execute(self, stmt: object, params: object = None) -> _FakeResult:
            sql = str(stmt)
            executed.append(sql)
            if "pg_advisory_unlock" in sql and fail_unlock:
                raise RuntimeError("connection dropped during unlock")
            return _FakeResult(True)

        async def invalidate(self) -> None:
            nonlocal invalidated
            invalidated = True

    class _FakeEngine:
        @contextlib.asynccontextmanager
        async def connect(self):  # type: ignore[no-untyped-def]
            yield _FakeConn()

    fake_db = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"),
        primary_engine=_FakeEngine(),
    )

    async with _acquire_migration_lock(
        cast(DB, fake_db),
        "migrations",
        None,
        lock_timeout=1.0,
        lock_ttl=30.0,
    ):
        pass

    assert isolation_levels == ["AUTOCOMMIT"]
    assert any("pg_try_advisory_lock" in sql for sql in executed)
    assert any("pg_advisory_unlock" in sql for sql in executed)
    assert invalidated is False

    fail_unlock = True
    with pytest.raises(RuntimeError, match="connection dropped during unlock"):
        async with _acquire_migration_lock(
            cast(DB, fake_db),
            "migrations",
            None,
            lock_timeout=1.0,
            lock_ttl=30.0,
        ):
            pass
    assert invalidated is True
