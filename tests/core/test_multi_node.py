"""Tests for multi-node boot guardrails, replica fallback, and cross-node contracts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, StartupError
from karu._boot_checks import warn_risky_settings
from karu.cache import create_cache_tables
from karu.cache.file_store import FileStore
from karu.cache.manager import CacheManager
from karu.cache.stores_extra import has_local_locks
from karu.config.env import Env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.db.errors import ConnectionLostError
from karu.queue import create_queue_tables
from karu.schema import Schema
from karu.session import create_sessions_table
from karu.settings import Setting, create_settings_table
from karu.testing import two_apps
from karu.testing.contracts import (
    contract_cross_node_queue,
    contract_cross_node_schedule,
    contract_cross_node_sessions,
    contract_cross_node_settings,
    contract_cross_node_shared_state,
)


class _RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def warning(self, event: str, **fields: Any) -> None:
        self.events.append((event, fields))

    def info(self, event: str, **fields: Any) -> None:
        return None


SITE_NAME = Setting("site.name", "Karu")


def test_app_cluster_rejects_local_drivers() -> None:
    with pytest.raises(StartupError) as exc_info:
        App(
            Options(
                env=Env(
                    {
                        "APP_ENV": "testing",
                        "APP_CLUSTER": "true",
                        "CACHE_DRIVER": "file",
                        "SESSION_DRIVER": "file",
                        "QUEUE_DRIVER": "memory",
                        "BROADCAST_DRIVER": "local",
                        "FEATURE_STORE": "memory",
                        "SETTINGS_STORE": "memory",
                        "DB_URL": "sqlite+aiosqlite:///:memory:",
                    }
                ),
                features={"beta": lambda _scope: False},
                settings=(SITE_NAME,),
            )
        )
    msg = str(exc_info.value)
    assert "CACHE_DRIVER='file'" in msg
    assert "SESSION_DRIVER='file'" in msg
    assert "QUEUE_DRIVER='memory'" in msg
    assert "BROADCAST_DRIVER='local'" in msg
    assert "FEATURE_STORE='memory'" in msg
    assert "SETTINGS_STORE='memory'" in msg
    assert "SQLite DB_URL" in msg


def test_multi_worker_in_production_rejects_memory_drivers() -> None:
    with pytest.raises(StartupError) as exc_info:
        App(
            Options(
                env=Env(
                    {
                        "APP_ENV": "production",
                        "APP_KEY": "base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                        "SERVER_WORKERS": "4",
                        "CACHE_DRIVER": "memory",
                        "SESSION_DRIVER": "memory",
                        "QUEUE_DRIVER": "memory",
                    }
                )
            )
        )
    msg = str(exc_info.value)
    assert "CACHE_DRIVER='memory'" in msg
    assert "SESSION_DRIVER='memory'" in msg
    assert "QUEUE_DRIVER='memory'" in msg


def test_app_cluster_warns_on_local_storage() -> None:
    logger = _RecordingLogger()
    app = App(
        Options(
            env=Env(
                {
                    "APP_ENV": "local",
                    "APP_KEY": "base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                    "APP_CLUSTER": "true",
                    "CACHE_DRIVER": "database",
                    "SESSION_DRIVER": "cookie",
                    "QUEUE_DRIVER": "database",
                    "DB_URL": "postgresql+psycopg://user:pass@localhost/app",
                }
            ),
            logger=logger,
        )
    )
    warn_risky_settings(app)
    assert [ev for ev, _ in logger.events] == ["cluster.local_storage"]


def test_has_local_locks_rejects_file_store_in_cluster_mode(tmp_path: Path) -> None:
    cache = CacheManager(stores={"default": FileStore(tmp_path / "cache")})
    assert not has_local_locks(cache, cluster=False)
    assert has_local_locks(cache, cluster=True)


async def test_db_read_replica_falls_back_to_primary_on_connection_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from karu._internal.json import SecretStr

    primary_url = SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'primary.db'}")
    replica_url = SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'replica.db'}")
    db = open_db(DatabaseConfig(url=primary_url, read_urls=(replica_url,)))
    try:
        await db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        await db.exec("INSERT INTO items (id, name) VALUES (1, 'from-primary')")

        seen_engines: list[bool] = []
        import karu.db.connection as conn_mod

        real_exec = conn_mod.execute_standalone

        async def _flaky_exec(db_arg: Any, engine: Any, fn: Any, **kwargs: Any) -> Any:
            is_replica = bool(kwargs.get("is_replica", False))
            seen_engines.append(is_replica)
            if is_replica:
                raise ConnectionLostError("replica unreachable")
            return await real_exec(db_arg, engine, fn, **kwargs)

        monkeypatch.setattr(conn_mod, "execute_standalone", _flaky_exec)

        # First read hits replica -> ConnectionLostError -> automatic fallback to primary.
        rows = await db.select("SELECT name FROM items WHERE id = 1")
        assert rows == [{"name": "from-primary"}]
        assert seen_engines == [True, False]

        # Second read skips unhealthy replica during cooldown and goes straight to primary.
        rows2 = await db.select("SELECT name FROM items WHERE id = 1")
        assert rows2 == [{"name": "from-primary"}]
        assert seen_engines == [True, False, False]
    finally:
        await db.close()


async def test_two_node_contracts_over_shared_database(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'shared.db'}"
    opts = Options(
        settings=(SITE_NAME,),
    )
    env = {
        "CACHE_DRIVER": "database",
        "SESSION_DRIVER": "database",
        "QUEUE_DRIVER": "database",
        "SETTINGS_STORE": "database",
    }
    async with two_apps(opts, env=env, db_url=db_url) as pair:
        schema = Schema(pair.a.app.db)
        await create_cache_tables(schema)
        await create_sessions_table(schema)
        await create_queue_tables(schema)
        await create_settings_table(schema)

        await contract_cross_node_shared_state(pair.a, pair.b)
        await contract_cross_node_sessions(pair.a, pair.b)
        await contract_cross_node_settings(pair.a, pair.b, SITE_NAME, "Alpha", "Beta")
        await contract_cross_node_schedule(pair.a, pair.b)
        await contract_cross_node_queue(pair.a, pair.b)


async def test_settings_version_bump_deferred_until_commit_and_skipped_on_rollback(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'settings_tx.db'}"
    opts = Options(settings=(SITE_NAME,))
    env = {"CACHE_DRIVER": "database", "SETTINGS_STORE": "database"}
    async with two_apps(opts, env=env, db_url=db_url) as pair:
        schema = Schema(pair.a.app.db)
        await create_cache_tables(schema)
        await create_settings_table(schema)

        async with pair.b.app.scope():
            assert await pair.b.app.settings.get(SITE_NAME) == "Karu"

        # Rolled-back transaction must NOT bump the shared version.
        version_before = await pair.a.app.cache.get("karu:settings:version")
        with pytest.raises(RuntimeError, match="abort"):
            async with pair.a.app.scope(), pair.a.app.db.transaction():
                await pair.a.app.settings.set(SITE_NAME, "RolledBack")
                assert await pair.a.app.cache.get("karu:settings:version") == version_before
                raise RuntimeError("abort")
        assert await pair.a.app.cache.get("karu:settings:version") == version_before

        # Committed transaction bumps version ONLY on commit, and Node B sees it immediately.
        async with pair.a.app.scope(), pair.a.app.db.transaction():
            await pair.a.app.settings.set(SITE_NAME, "Committed")
            assert await pair.a.app.cache.get("karu:settings:version") == version_before
            # Node B reading before commit must not poison its snapshot with a premature version.
            async with pair.b.app.scope():
                assert await pair.b.app.settings.get(SITE_NAME) == "Karu"
        assert await pair.a.app.cache.get("karu:settings:version") != version_before
        async with pair.b.app.scope():
            assert await pair.b.app.settings.get(SITE_NAME) == "Committed"

        # RefreshDatabase-style as_committed=True transaction awaits after_commit without warning.
        version_after = await pair.a.app.cache.get("karu:settings:version")
        async with pair.a.app.scope(), pair.a.app.db.transaction() as tx:
            tx.as_committed = True
            await pair.a.app.settings.reset(SITE_NAME)
            assert await pair.a.app.cache.get("karu:settings:version") != version_after


async def test_app_cluster_single_worker_uses_unshared_broadcast_driver() -> None:
    app = App(
        Options(
            env=Env(
                {
                    "APP_ENV": "testing",
                    "APP_CLUSTER": "true",
                    "SERVER_WORKERS": "1",
                    "CACHE_DRIVER": "database",
                    "SESSION_DRIVER": "cookie",
                    "QUEUE_DRIVER": "database",
                    "DB_URL": "postgresql+psycopg://user:pass@localhost/app",
                }
            )
        )
    )
    async with app, app.scope():
        with pytest.raises(RuntimeError, match="BROADCAST_DRIVER is not set"):
            await app.broadcaster.publish("news", "published", {})


async def test_db_replica_fallback_for_readonly_session_and_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    import sqlalchemy as sa

    import karu.db._session as session_mod
    from karu._internal.json import SecretStr

    cursor_mod = importlib.import_module("karu.db.cursor")

    primary_url = SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'primary2.db'}")
    replica_url = SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'replica2.db'}")
    db = open_db(DatabaseConfig(url=primary_url, read_urls=(replica_url,)))
    try:
        await db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        await db.exec("INSERT INTO items (id, name) VALUES (1, 'primary-row')")

        real_open_conn = session_mod.open_connection
        seen_session_replica: list[bool] = []

        async def _flaky_open_conn(engine: Any, *args: Any, **kwargs: Any) -> Any:
            is_rep = engine is not db.primary_engine
            seen_session_replica.append(is_rep)
            if is_rep:
                raise ConnectionLostError("replica down")
            return await real_open_conn(engine, *args, **kwargs)

        monkeypatch.setattr(session_mod, "open_connection", _flaky_open_conn)
        async with db.session(read_only=True) as sess:
            res = await sess.execute(sa.text("SELECT name FROM items WHERE id = 1"))
            assert res.scalar_one() == "primary-row"
        assert seen_session_replica == [True, False]

        # Clear cooldown and verify db.cursor() also falls back to primary.
        db._replica_unhealthy_until.clear()
        real_open_cursor = cursor_mod.open_cursor_stream
        seen_cursor_replica: list[bool] = []

        async def _flaky_open_cursor(engine: Any, *args: Any, **kwargs: Any) -> Any:
            is_rep = engine is not db.primary_engine
            seen_cursor_replica.append(is_rep)
            if is_rep:
                raise ConnectionLostError("replica down")
            return await real_open_cursor(engine, *args, **kwargs)

        monkeypatch.setattr(cursor_mod, "open_cursor_stream", _flaky_open_cursor)
        async with db.cursor("SELECT name FROM items WHERE id = 1") as rows:
            collected = [row async for row in rows]
        assert collected == [{"name": "primary-row"}]
        assert seen_cursor_replica == [True, False]
    finally:
        await db.close()


async def test_settings_overrides_skips_shared_version_lookup_inside_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'settings_overrides_tx.db'}"
    opts = Options(settings=(SITE_NAME,))
    env = {"CACHE_DRIVER": "database", "SETTINGS_STORE": "database"}
    async with two_apps(opts, env=env, db_url=db_url) as pair:
        schema = Schema(pair.a.app.db)
        await create_cache_tables(schema)
        await create_settings_table(schema)

        calls = 0
        real_read = pair.a.app.settings._read_shared_version

        async def _counted_read() -> Any:
            nonlocal calls
            calls += 1
            return await real_read()

        monkeypatch.setattr(pair.a.app.settings, "_read_shared_version", _counted_read)

        async with pair.a.app.scope():
            async with pair.a.app.db.transaction():
                await pair.a.app.settings.set(SITE_NAME, "InsideTx")
                overrides = await pair.a.app.settings.overrides()
                assert overrides == {"site.name": "InsideTx"}
                assert calls == 0

            overrides_outside = await pair.a.app.settings.overrides()
            assert overrides_outside == {"site.name": "InsideTx"}
            assert calls == 1


def test_app_cluster_rejects_sqlite_configured_via_options_config(tmp_path: Path) -> None:
    from karu import SecretStr
    from karu.config import (
        AppConfig,
        BroadcastConfig,
        CacheConfig,
        Config,
        QueueConfig,
        RedisConfig,
        SessionConfig,
    )

    with pytest.raises(StartupError) as exc_info:
        App(
            Options(
                config=Config(
                    app=AppConfig(env="testing", cluster=True),
                    database=DatabaseConfig(
                        url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'cfg.db'}")
                    ),
                ),
            )
        )
    msgs = [str(e) for e in exc_info.value.exceptions]
    assert any("SQLite DB_URL" in m for m in msgs)

    # A stateless/Redis-only app leaving DatabaseConfig at its default must boot cleanly.
    stateless_app = App(
        Options(
            config=Config(
                app=AppConfig(env="testing", cluster=True),
                cache=CacheConfig(driver="redis"),
                session=SessionConfig(driver="cookie"),
                queue=QueueConfig(driver="redis"),
                broadcast=BroadcastConfig(driver="redis"),
                redis=RedisConfig(url=SecretStr("redis://localhost:6379/0")),
            ),
        )
    )
    assert stateless_app.config.app.cluster is True


def test_settings_manager_disables_version_cache_for_file_store_in_cluster(
    tmp_path: Path,
) -> None:
    from karu.cache import FileStore

    app = App(
        Options(
            env=Env(
                {
                    "APP_ENV": "testing",
                    "APP_CLUSTER": "true",
                    "CACHE_DRIVER": "database",
                    "SESSION_DRIVER": "cookie",
                    "QUEUE_DRIVER": "database",
                    "SETTINGS_STORE": "database",
                    "DB_URL": "postgresql+psycopg://user:pass@localhost/app",
                }
            ),
            cache_stores={"default": FileStore(tmp_path / "cache")},
        )
    )
    assert app.settings._version_cache is None
