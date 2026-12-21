"""Tests for RefreshDatabase, as_committed, statement_savepoints, and strip_replicas."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import pytest

from karu._internal.json import SecretStr
from karu.app import App
from karu.config.env import Env
from karu.config.models import DatabaseConfig
from karu.db import DB, QueryEvent, UniqueViolationError, open_db
from karu.migrate import Migration
from karu.options import Options
from karu.schema import Schema
from karu.seed import seeder
from karu.testing import RefreshDatabase, TestClient, seed_once


def _postgres_url() -> str | None:
    return os.environ.get("KARU_TEST_POSTGRES_URL")


def _with_search_path(pg_url: str, schema_name: str) -> str:
    parsed = urlparse(pg_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing = params.get("options", "").strip()
    opt = f"-csearch_path={schema_name}"
    params["options"] = f"{existing} {opt}".strip() if existing else opt
    return urlunparse(parsed._replace(query=urlencode(params)))


@asynccontextmanager
async def _isolated_pg_schema(pg_url: str) -> AsyncGenerator[str]:
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        await admin.exec(f'CREATE SCHEMA "{schema_name}"')
        yield _with_search_path(pg_url, schema_name)
    finally:
        try:
            await admin.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        finally:
            await admin.close()


def _items_migration() -> Migration:
    async def up(schema: Schema) -> None:
        await schema.create(
            "items",
            lambda t: (
                t.id(),
                t.string("slug", 100).unique(),
                t.string("label", 100),
            ),
        )

    return Migration(name="m001_create_items", up=up)


async def test_refresh_database_rolls_back_and_migrates_once_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "refresh.db"
    db1 = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{db_file}")))
    db2 = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{db_file}")))
    mig_runs = 0

    async def up(schema: Schema) -> None:
        nonlocal mig_runs
        mig_runs += 1
        if not await schema.has_table("items"):
            await schema.create(
                "items",
                lambda t: (t.id(), t.string("slug", 100).unique(), t.string("label", 100)),
            )

    migration = Migration(name="m001_create_items", up=up)
    try:
        async with RefreshDatabase(db1, migrations=(migration,)):
            await db1.table("items").insert({"slug": "a", "label": "Alpha"})
            assert await db1.table("items").count() == 1
        assert await db1.table("items").count() == 0
        assert mig_runs == 1

        # Second RefreshDatabase on same DB skips migration; db1._karu_migrated is True.
        async with RefreshDatabase(db1, migrations=(migration,)):
            await db1.table("items").insert({"slug": "b", "label": "Beta"})
            assert await db1.table("items").count() == 1
        assert await db1.table("items").count() == 0
        assert mig_runs == 1

        # Migrated state does NOT leak to a distinct DB instance.
        assert db2._karu_migrated is False
        async with RefreshDatabase(db2, migrations=(migration,)):
            assert await db2.table("items").count() == 0
        assert db2._karu_migrated is True

        # Exception inside body still rolls back and re-raises original exception.
        with pytest.raises(RuntimeError, match="boom"):
            async with RefreshDatabase(db1, migrations=(migration,)):
                await db1.table("items").insert({"slug": "err", "label": "Err"})
                raise RuntimeError("boom")
        assert await db1.table("items").count() == 0
    finally:
        await db1.close()
        await db2.close()


async def test_refresh_database_as_committed_fires_nested_after_commit() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        async with RefreshDatabase(db, migrations=(_items_migration(),)):
            observed: list[int] = []

            async def _check_row() -> None:
                observed.append(await db.table("items").count())

            # Nested savepoint commit fires immediately while outer tx is still open.
            async with db.transaction() as sp:
                await db.table("items").insert({"slug": "sp1", "label": "One"})
                sp.after_commit(_check_row)
            assert observed == [1]

            # Nested savepoint rollback discards its callbacks.
            discarded: list[str] = []
            with pytest.raises(RuntimeError, match="rollback-sp"):
                async with db.transaction() as sp_bad:
                    await db.table("items").insert({"slug": "sp2", "label": "Two"})
                    sp_bad.after_commit(lambda: discarded.append("nope"))
                    raise RuntimeError("rollback-sp")
            assert discarded == []
            assert await db.table("items").count() == 1

            # Deeper nesting (depth 3 -> 2 -> 1) waits until depth 2 commits.
            deep_events: list[str] = []
            async with db.transaction():
                async with db.transaction() as sp_inner:
                    sp_inner.after_commit(lambda: deep_events.append("inner"))
                assert deep_events == []
            assert deep_events == ["inner"]

        # Outer RefreshDatabase rollback cleans everything up.
        assert await db.table("items").count() == 0
    finally:
        await db.close()


async def test_strip_replicas_only_inside_refresh_database(tmp_path: Path) -> None:
    primary_file = tmp_path / "primary.db"
    replica_file = tmp_path / "replica.db"
    primary_url = f"sqlite+aiosqlite:///{primary_file}"
    replica_url = f"sqlite+aiosqlite:///{replica_file}"

    # Seed schema/rows into both files so replica reads succeed independently.
    p_setup = open_db(DatabaseConfig(url=SecretStr(primary_url)))
    r_setup = open_db(DatabaseConfig(url=SecretStr(replica_url)))
    try:
        for conn_db in (p_setup, r_setup):
            await conn_db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
        await p_setup.table("items").insert({"id": 1, "label": "primary-row"})
        await r_setup.table("items").insert({"id": 1, "label": "replica-row"})
    finally:
        await p_setup.close()
        await r_setup.close()

    # Without RefreshDatabase, replicas remain active and serve reads.
    db_live = open_db(
        DatabaseConfig(url=SecretStr(primary_url), read_urls=(SecretStr(replica_url),))
    )
    events_live: list[QueryEvent] = []
    db_live.on_query(events_live.append)
    try:
        assert len(db_live.read_engines) == 1
        rows = await db_live.table("items").get()
        assert rows[0]["label"] == "replica-row"
        assert events_live[-1].is_replica is True
    finally:
        await db_live.close()

    # With RefreshDatabase, replicas are stripped so reads hit primary tx.
    db_test = open_db(
        DatabaseConfig(url=SecretStr(primary_url), read_urls=(SecretStr(replica_url),))
    )
    try:
        assert len(db_test.read_engines) == 1
        async with RefreshDatabase(db_test):
            assert db_test.read_engines == ()
            rows = await db_test.table("items").get()
            assert rows[0]["label"] == "primary-row"
    finally:
        await db_test.close()


async def test_test_client_refresh_database_and_seed_once() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    seed_calls = 0

    async def _seed(d: DB) -> None:
        nonlocal seed_calls
        seed_calls += 1
        await d.table("items").insert({"slug": "seeded", "label": "Seeded"})

    app = App(
        Options(
            env=Env({"APP_ENV": "testing"}),
            db=db,
            migrations=(_items_migration(),),
            seeders=(seeder("items_seed", _seed),),
        )
    )
    try:
        async with TestClient(app) as client:
            async with client.refresh_database(seed=True):
                assert await db.table("items").count() == 1
                await db.table("items").insert({"slug": "extra", "label": "Extra"})
                assert await db.table("items").count() == 2
            assert seed_calls == 1
            # Seeded row persists across tests; the test-local "extra" row rolled back.
            assert await db.table("items").count() == 1

            # Second seed_once is a no-op on the same DB instance.
            assert await client.seed_once() == []
            assert await seed_once(db) == []
            assert seed_calls == 1
    finally:
        await db.close()


@pytest.mark.integration
async def test_postgres_refresh_database_and_statement_savepoints() -> None:
    pg_url = _postgres_url()
    if not pg_url:
        pytest.skip("KARU_TEST_POSTGRES_URL not set")

    async with _isolated_pg_schema(pg_url) as scoped_url:
        db = open_db(DatabaseConfig(url=SecretStr(scoped_url)))
        try:
            async with RefreshDatabase(
                db,
                migrations=(_items_migration(),),
                statement_savepoints=True,
            ):
                await db.table("items").insert({"slug": "dup", "label": "First"})
                with pytest.raises(UniqueViolationError):
                    await db.table("items").insert({"slug": "dup", "label": "Second"})

                # Outer transaction remains healthy thanks to statement savepoints!
                await db.table("items").insert({"slug": "ok", "label": "AfterError"})
                rows = await db.table("items").order_by("slug", "asc").get()
                assert [r["slug"] for r in rows] == ["dup", "ok"]

            # Everything rolled back cleanly on exit.
            assert await db.table("items").count() == 0
        finally:
            await db.close()
