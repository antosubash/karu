"""Regression tests: after_commit under RefreshDatabase, flexible() tracking, SQLite memory."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from karu import App, Options, Routes
from karu._internal.json import SecretStr
from karu._internal.scope import after_commit
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import TransactionConcurrencyError, open_db
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import RefreshDatabase, TestClient
from karu.web import BadRequestError, Request
from karu.web.response import json_response

# ---------------------------------------------------------------------------
# 1. after_commit under RefreshDatabase
# ---------------------------------------------------------------------------


async def test_after_commit_runs_immediately_when_only_test_tx_open(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'ac.db'}")))
    seen: list[str] = []
    try:
        async with RefreshDatabase(db, migrations=[]) as tx:
            tx.after_commit(lambda: seen.append("sync"))
            assert seen == ["sync"]

            async def _async_cb() -> None:
                seen.append("async")

            res = after_commit(_async_cb)
            assert res is not None
            await res
            assert seen == ["sync", "async"]
    finally:
        await db.close()


async def test_after_commit_nested_app_tx_still_defers_until_commit(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'ac2.db'}")))
    seen: list[str] = []
    try:
        async with RefreshDatabase(db, migrations=[]):
            async with db.transaction():
                after_commit(lambda: seen.append("outer"))
                async with db.transaction():
                    after_commit(lambda: seen.append("inner"))
                assert seen == []
            assert seen == ["outer", "inner"]

            with pytest.raises(RuntimeError, match="boom"):
                async with db.transaction():
                    after_commit(lambda: seen.append("rolled-back"))
                    raise RuntimeError("boom")
            assert "rolled-back" not in seen
    finally:
        await db.close()


async def test_after_commit_event_listener_runs_under_refresh_database(tmp_path: Path) -> None:
    app = App(Options(env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'e.db'}"})))
    seen: list[str] = []

    class Ping:
        pass

    async def _listener(_e: Ping) -> None:
        seen.append("listener")

    app.events.listen(Ping, _listener, after_commit=True)
    try:
        async with TestClient(app), RefreshDatabase(app):
            await app.events.dispatch(Ping())
            assert seen == ["listener"]
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 2. cache.flexible() background refresh tracked by wait_background
# ---------------------------------------------------------------------------


async def test_wait_background_awaits_flexible_refresh() -> None:
    app = App(Options(env=read_testing_env()))
    calls: list[int] = []
    gate = asyncio.Event()
    try:
        async with TestClient(app) as client:

            async def factory() -> int:
                if len(calls) >= 1:
                    await gate.wait()
                calls.append(1)
                return len(calls)

            assert await app.cache.flexible("k", 10, 100, factory) == 1
            client.travel(timedelta(seconds=11))  # fresh -> stale
            assert await app.cache.flexible("k", 10, 100, factory) == 1  # stale value, refresh
            assert len(calls) == 1
            assert await client.wait_background(timeout=0.05) is False  # refresh still pending
            gate.set()
            assert await client.wait_background(timeout=2) is True
            assert len(calls) == 2
            assert await app.cache.get("k") == 2
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 3. sqlite :memory: serves concurrent requests
# ---------------------------------------------------------------------------


async def test_sqlite_memory_serves_concurrent_requests() -> None:
    async def up(schema: Schema) -> None:
        def bp(t: Blueprint) -> None:
            t.id()
            t.string("name", 80)

        await schema.create("mem_items", bp)

    def _routes(r: Any) -> None:
        async def add(req: Request) -> Any:
            name = req.query_params.get("n", "x")
            async with req.app.db.transaction():
                await req.app.db.table("mem_items").insert({"name": name})
                await asyncio.sleep(0.02)  # force overlap between requests
            return json_response({"ok": True})

        async def count(req: Request) -> Any:
            return json_response({"n": await req.app.db.table("mem_items").count()})

        r.get("/add", add)
        r.get("/count", count)

    app = App(
        Options(
            env=read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:"}),
            routes=Routes(web=_routes),
            migrations=(Migration("001_mem", up=up),),
        )
    )
    try:
        async with TestClient(app) as client:
            await app.migrator().run()
            results = await asyncio.gather(*(client.get(f"/add?n={i}") for i in range(8)))
            assert [r.status_code for r in results] == [200] * 8, results[0].text[:600]
            assert (await client.get("/count")).json() == {"n": 8}
    finally:
        await app.close()


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


async def test_requests_take_turns_on_the_tests_transaction(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def up(schema: Schema) -> None:
        await schema.create("turns", lambda t: (t.id(), t.string("name")))

    committed: list[str] = []

    def _routes(r: Any) -> None:
        async def nested(req: Request) -> Any:
            name = req.query_params["n"]
            async with req.app.db.session() as session:
                await session.execute(sa.text("INSERT INTO turns (name) VALUES (:n)"), {"n": name})
                await asyncio.sleep(0.01)  # let the other requests in
                after_commit(lambda: committed.append(name))
                if name == "3":
                    raise BadRequestError("undone")
            return json_response({})

        async def plain(req: Request) -> Any:
            after_commit(lambda: committed.append("plain"))
            await req.app.db.table("turns").insert({"name": "plain"})
            return json_response({})

        r.get("/nested", nested)
        r.get("/plain", plain)

    options = Options(
        env=read_testing_env({"DB_URL": db_url}),
        routes=Routes(web=_routes),
        migrations=(Migration("001_turns", up=up),),
    )
    async with TestClient(options) as client, client.refresh_database():
        paths = [path for n in range(5) for path in (f"/nested?n={n}", "/plain")]
        async with asyncio.timeout(20):
            results = await asyncio.gather(*(client.get(path) for path in paths))
        assert sorted(r.status_code for r in results) == [200] * 9 + [400]
        names = sorted(await client.app.db.table("turns").pluck("name"))
        assert names == sorted(committed) == ["0", "1", "2", "4", *["plain"] * 5]

        # A task of the one that has the turn can't wait for it.
        async with client.app.db.transaction():
            with pytest.raises(TransactionConcurrencyError):
                await asyncio.create_task(client.app.db.table("turns").count())

        # One that outlives the transaction waits like any other.
        started = asyncio.Event()

        async def late() -> int:
            await started.wait()
            return await client.app.db.table("turns").count()

        async with client.app.db.transaction():
            tasks = [asyncio.create_task(late()) for _ in range(3)]
        started.set()
        assert await asyncio.gather(*tasks) == [9, 9, 9]

        # Two that wait for each other fail instead of blocking the test.
        monkeypatch.setattr("karu.db.tx._TURN_SECONDS", 0.05)

        async def other() -> None:
            await client.app.db.table("turns").count()

        stuck = asyncio.create_task(other())
        async with client.app.db.transaction():
            with pytest.raises(TransactionConcurrencyError, match="waiting for each other"):
                await stuck
