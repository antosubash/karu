"""Regression tests for RefreshDatabase test tx preservation in karu.task and karu.background."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import Options, Routes, db, orm, task
from karu._internal.json import SecretStr
from karu._internal.scope import (
    after_commit,
    create_background_context,
    current_unit,
    without_transaction,
)
from karu.config import DatabaseConfig, read_testing_env
from karu.db import TransactionConcurrencyError, open_db
from karu.migrate import Migration
from karu.schema import Schema
from karu.testing import RefreshDatabase, TestClient
from karu.web import Request, Response, json_response


class _Base(orm.Model, DeclarativeBase):
    pass


class _Item(_Base):
    __tablename__ = "tx_iso_items"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str] = mapped_column(default="")


def _items_migration() -> Migration:
    async def up(schema: Schema) -> None:
        await schema.create("tx_iso_items", lambda t: (t.id(), t.string("name", 100)))

    return Migration(name="001_tx_iso_items", up=up)


@pytest.fixture(params=["sqlite-memory", "sqlite-file", "postgresql"])
def refresh_db_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite-memory":
        return "sqlite+aiosqlite:///:memory:"
    if request.param == "sqlite-file":
        return f"sqlite+aiosqlite:///{tmp_path / 'refresh.db'}"
    return request.getfixturevalue("pg_schema_url")


async def _seed_items(*names: str) -> None:
    async with db.session() as session:
        session.add_all([_Item(name=n) for n in names])


async def _session_count() -> int:
    async with db.session(read_only=True) as session:
        return int(await session.scalar(sa.select(sa.func.count()).select_from(_Item)) or 0)


async def _session_names() -> list[str]:
    async with db.session(read_only=True) as session:
        rows = await session.scalars(sa.select(_Item.name).order_by(_Item.name))
        return list(rows.all())


async def test_task_both_and_map_see_refresh_database_rows(refresh_db_url: str) -> None:
    def _routes(r: Any) -> None:
        async def summary(_req: Request) -> Response:
            total, names = await task.both(_session_count, _session_names)
            table_total, table_names = await task.both(
                lambda: karu.require_app().db.table("tx_iso_items").count(),
                lambda: karu.require_app().db.table("tx_iso_items").order_by("name").pluck("name"),
            )
            return json_response(
                {
                    "total": total,
                    "names": names,
                    "table_total": table_total,
                    "table_names": table_names,
                }
            )

        r.get("/summary", summary)

    options = Options(
        env=read_testing_env({"DB_URL": refresh_db_url}),
        routes=Routes(web=_routes),
        migrations=(_items_migration(),),
    )
    async with TestClient(options) as client:
        async with client.refresh_database():
            await _seed_items("alpha", "beta", "gamma")

            async with asyncio.timeout(10):
                res = await client.get("/summary")
                assert res.status_code == 200
                assert res.json() == {
                    "total": 3,
                    "names": ["alpha", "beta", "gamma"],
                    "table_total": 3,
                    "table_names": ["alpha", "beta", "gamma"],
                }

                async def lookup_one(name: str) -> bool:
                    async with db.session(read_only=True) as session:
                        found = await session.scalar(sa.select(_Item.id).where(_Item.name == name))
                        return found is not None

                found_flags = await task.map(
                    ["alpha", "beta", "missing", "gamma"], lookup_one, concurrency=4
                )
                assert found_flags == [True, True, False, True]

                async def insert_one(label: str) -> str:
                    await client.app.db.table("tx_iso_items").insert({"name": label})
                    return label

                written = await task.map(["delta", "epsilon"], insert_one, concurrency=2)
                assert written == ["delta", "epsilon"]
                assert await _session_count() == 5

        assert await client.app.db.table("tx_iso_items").count() == 0


async def test_background_and_request_background_share_refresh_database_tx(
    refresh_db_url: str,
) -> None:
    def _routes(r: Any) -> None:
        async def app_bg(req: Request) -> Response:
            app = req.app

            async def _work() -> None:
                existing = await app.db.table("tx_iso_items").order_by("name").pluck("name")
                async with db.session() as session:
                    session.add(_Item(name=f"bg-saw-{len(existing)}"))

            karu.background(_work)
            return json_response({"queued": True})

        async def app_bg_in_tx(req: Request) -> Response:
            app = req.app
            should_fail = req.query_params.get("fail") == "1"

            async def _work() -> None:
                count = await _session_count()
                await app.db.table("tx_iso_items").insert({"name": f"after-tx-{count}"})

            try:
                async with app.db.transaction():
                    await app.db.table("tx_iso_items").insert({"name": "tx-row"})
                    karu.background(_work)
                    if should_fail:
                        raise RuntimeError("rollback-tx")
            except RuntimeError:
                return json_response({"rolled_back": True}, status=409)
            return json_response({"committed": True})

        async def req_bg(req: Request) -> Response:
            app = req.app

            async def _hook() -> None:
                existing = await _session_names()
                await app.db.table("tx_iso_items").insert({"name": f"req-bg-{len(existing)}"})

            req.background(_hook)
            return json_response({"ok": True})

        r.post("/app-bg", app_bg)
        r.post("/app-bg-tx", app_bg_in_tx)
        r.post("/req-bg", req_bg)

    options = Options(
        env=read_testing_env({"DB_URL": refresh_db_url}),
        routes=Routes(web=_routes),
        migrations=(_items_migration(),),
    )
    async with TestClient(options) as client:
        async with client.refresh_database():
            await _seed_items("factory-1")

            async with asyncio.timeout(10):
                (await client.post("/app-bg")).assert_ok()
                assert await client.wait_background(timeout=5.0)
                assert await _session_names() == ["bg-saw-1", "factory-1"]

                # Rolled-back explicit transaction must not launch deferred background work.
                assert (await client.post("/app-bg-tx?fail=1")).status_code == 409
                assert await client.wait_background(timeout=5.0)
                assert await _session_names() == ["bg-saw-1", "factory-1"]

                # Committed explicit transaction launches background work after releasing its turn.
                (await client.post("/app-bg-tx")).assert_ok()
                assert await client.wait_background(timeout=5.0)
                assert await _session_names() == ["after-tx-3", "bg-saw-1", "factory-1", "tx-row"]

                # request.background() hooks also see and write inside the RefreshDatabase tx.
                (await client.post("/req-bg")).assert_ok()
                assert await client.wait_background(timeout=5.0)
                assert await _session_names() == [
                    "after-tx-3",
                    "bg-saw-1",
                    "factory-1",
                    "req-bg-4",
                    "tx-row",
                ]

        assert await client.app.db.table("tx_iso_items").count() == 0


async def test_cache_flexible_refresh_from_open_tx_waits_for_turn_under_refresh_database(
    refresh_db_url: str,
) -> None:
    options = Options(
        env=read_testing_env({"DB_URL": refresh_db_url, "CACHE_DRIVER": "memory"}),
        migrations=(_items_migration(),),
    )
    async with TestClient(options) as client:
        async with client.refresh_database():
            await _seed_items("initial")

            async def load_count() -> int:
                return await _session_count()

            assert await client.app.cache.flexible("item_count", 1.0, 60.0, load_count) == 1
            client.travel(5)

            # Trigger stale-while-revalidate refresh while holding an explicit transaction turn;
            # create_background_context() clears _turns so the refresh waits instead of crashing.
            async with client.app.db.transaction():
                await client.app.db.table("tx_iso_items").insert({"name": "second"})
                stale = await client.app.cache.flexible("item_count", 1.0, 60.0, load_count)
                assert stale == 1
                await asyncio.sleep(0.02)

            async with asyncio.timeout(10):
                assert await client.wait_background(timeout=5.0)
            assert await client.app.cache.flexible("item_count", 1.0, 60.0, load_count) == 2

        assert await client.app.db.table("tx_iso_items").count() == 0


async def test_cancelled_task_releases_refresh_database_turn_lock(refresh_db_url: str) -> None:
    options = Options(
        env=read_testing_env({"DB_URL": refresh_db_url}),
        migrations=(_items_migration(),),
    )
    async with TestClient(options) as client, client.refresh_database():
        await _seed_items("keep")
        holding_turn = asyncio.Event()
        release_hold = asyncio.Event()

        async def slow_session_reader() -> str:
            async with db.session(read_only=True) as session:
                _ = await session.scalar(sa.select(sa.func.count()).select_from(_Item))
                holding_turn.set()
                await release_hold.wait()
            return "slow"

        async def fast_winner() -> str:
            await holding_turn.wait()
            return "fast"

        # task.first cancels slow_session_reader while it holds the test tx turn lock.
        async with asyncio.timeout(10):
            winner = await task.first(slow_session_reader, fast_winner)
            assert winner == "fast"
            # The lock and SQLite PRAGMA query_only must be cleanly released for writes.
            await client.app.db.table("tx_iso_items").insert({"name": "after-cancel"})
            assert await _session_names() == ["after-cancel", "keep"]

        # Also test cancelling a task while it is waiting for the turn lock.
        blocker_entered = asyncio.Event()
        blocker_release = asyncio.Event()

        async def holder() -> None:
            async with client.app.db.transaction():
                blocker_entered.set()
                await blocker_release.wait()

        async def waiter() -> int:
            return await _session_count()

        holder_task = asyncio.create_task(holder())
        await blocker_entered.wait()
        waiter_task = asyncio.create_task(task.run(waiter))
        await asyncio.sleep(0.02)
        waiter_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter_task
        blocker_release.set()
        await holder_task

        assert await _session_count() == 2


async def test_raw_refresh_database_without_app_binds_after_commit_in_task_savepoint() -> None:
    database = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        async with RefreshDatabase(database, migrations=(_items_migration(),)):
            await database.table("tx_iso_items").insert({"name": "seed"})
            fired: list[str] = []

            async def commit_branch() -> int:
                async with database.transaction():
                    await database.table("tx_iso_items").insert({"name": "committed"})
                    after_commit(lambda: fired.append("committed"))
                return await database.table("tx_iso_items").count()

            async def rollback_branch() -> str:
                with pytest.raises(RuntimeError, match="abort"):
                    async with database.transaction():
                        await database.table("tx_iso_items").insert({"name": "discarded"})
                        after_commit(lambda: fired.append("discarded"))
                        raise RuntimeError("abort")
                return "rolled-back"

            count, status = await task.both(commit_branch, rollback_branch)
            assert status == "rolled-back"
            assert count >= 2
            assert fired == ["committed"]
            names = await database.table("tx_iso_items").order_by("name").pluck("name")
            assert names == ["committed", "seed"]
    finally:
        await database.close()


async def test_explicit_transaction_isolation_and_fail_fast(tmp_path: Path) -> None:
    file_url = f"sqlite+aiosqlite:///{tmp_path / 'prod_iso.db'}"
    options = Options(
        env=read_testing_env({"DB_URL": file_url}),
        migrations=(_items_migration(),),
    )
    async with TestClient(options) as client:
        await client.app.migrator().run()
        async with client.scope():
            await _seed_items("committed-base")

            # Outside RefreshDatabase: task.both and background leave the caller's app transaction.
            bg_seen: list[tuple[bool, list[str]]] = []
            async with client.app.db.transaction():
                await client.app.db.table("tx_iso_items").insert({"name": "uncommitted-parent"})
                assert client.app.db.in_transaction() is True

                async def check_child() -> tuple[bool, list[str]]:
                    return (
                        client.app.db.in_transaction(),
                        await client.app.db.table("tx_iso_items").order_by("name").pluck("name"),
                    )

                left, right = await task.both(check_child, check_child)
                assert left == (False, ["committed-base"])
                assert right == (False, ["committed-base"])

                unit = current_unit()
                assert unit is not None
                bg_ctx = create_background_context(unit)
                assert bg_ctx.run(client.app.db.in_transaction) is False

                async def bg_check() -> None:
                    names = await client.app.db.table("tx_iso_items").order_by("name").pluck("name")
                    bg_seen.append((client.app.db.in_transaction(), names))

                karu.background(bg_check)
                # Deferred until parent commits.
                assert bg_seen == []

            assert await client.wait_background(timeout=5.0)
            assert bg_seen == [(False, ["committed-base", "uncommitted-parent"])]

            # Explicit app transaction still fails fast on concurrent same-tx access (no lock).
            async with client.app.db.transaction() as tx:
                with tx.acquire_guard(), pytest.raises(TransactionConcurrencyError):
                    await client.app.db.table("tx_iso_items").count()

        # Inside RefreshDatabase + explicit db.transaction(): child task fails fast instead of
        # waiting 30s for its own parent's lock, and without_transaction() still suppresses test tx.
        async with client.refresh_database():
            async with client.app.db.transaction():
                with pytest.raises(ExceptionGroup) as caught:
                    await task.both(
                        lambda: client.app.db.table("tx_iso_items").count(),
                        lambda: client.app.db.table("tx_iso_items").count(),
                    )
                assert all(
                    isinstance(exc, TransactionConcurrencyError) for exc in caught.value.exceptions
                )

            with without_transaction():
                unit = current_unit()
                assert unit is not None
                assert create_background_context(unit).run(client.app.db.in_transaction) is False
                in_tx_child, _ = await task.both(
                    client.app.db.in_transaction, client.app.db.in_transaction
                )
                assert in_tx_child is False
