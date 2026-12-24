"""Round-5 DX regressions: after-commit callbacks must not hold the committed connection."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.config import DatabaseConfig
from karu.db import DB, BaseTransactionObserver, open_db
from karu.schema import Schema
from karu.testing.services import require_postgres


async def _make_counter_table(db: DB) -> None:
    await Schema(db).create("r5_tx_items", lambda t: (t.id(), t.string("name", 40)))


async def _concurrent_after_commit_queries(db: DB, workers: int) -> list[int]:
    seen: list[int] = []

    async def one(i: int) -> None:
        async with db.transaction() as tx:
            await db.table("r5_tx_items").insert({"name": f"n{i}"})

            async def after() -> None:
                # Needs a connection: must not wait on the one held by the committed tx.
                seen.append(int(await db.table("r5_tx_items").count()))

            tx.after_commit(after)

    await asyncio.wait_for(asyncio.gather(*(one(i) for i in range(workers))), timeout=10)
    return seen


async def test_after_commit_callback_can_query_with_single_connection_pool() -> None:
    # In-memory SQLite uses a pool of exactly one connection, so a callback that runs while the
    # committed connection is still checked out waits for the pool timeout (deadlock).
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await _make_counter_table(db)
        seen = await _concurrent_after_commit_queries(db, workers=4)
        assert sorted(seen)[-1] == 4
        assert len(seen) == 4
    finally:
        await db.close()


async def test_after_commit_observer_and_callback_run_after_connection_release() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await _make_counter_table(db)
        pool: Any = db.primary_engine.pool
        checked_out: list[int] = []
        async with db.transaction() as tx:
            await db.table("r5_tx_items").insert({"name": "x"})
            tx.after_commit(lambda: checked_out.append(pool.checkedout()))
        assert checked_out == [0]
    finally:
        await db.close()


async def test_after_commit_concurrency_above_pool_size_postgres() -> None:
    pg_url = require_postgres()
    db = open_db(DatabaseConfig(url=SecretStr(pg_url), pool_size=2, max_overflow=0))
    try:
        await Schema(db).drop_if_exists("r5_tx_items")
        await _make_counter_table(db)
        seen = await _concurrent_after_commit_queries(db, workers=8)
        assert len(seen) == 8
    finally:
        await Schema(db).drop_if_exists("r5_tx_items")
        await db.close()


async def test_non_db_timeout_and_os_error_not_wrapped_as_db_error() -> None:
    import pytest

    from karu import Options
    from karu.testing import TestClient

    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        with pytest.raises(TimeoutError, match="No WebSocket message"):
            async with db.transaction():
                raise TimeoutError("No WebSocket message within 5.0s.")

        with pytest.raises(FileNotFoundError, match=r"missing\.txt"):
            async with db.transaction():
                raise FileNotFoundError("missing.txt")
    finally:
        await db.close()

    async with TestClient(Options()) as client:
        with pytest.raises(TimeoutError, match="ws timed out"):
            async with client.refresh_database():
                raise TimeoutError("ws timed out")


async def test_connect_os_and_timeout_errors_still_translate_to_db_error() -> None:
    from typing import cast

    import pytest

    from karu.db.engine import connect_with_retry, execute_standalone
    from karu.db.errors import DBError

    class _FailingEngine:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        async def connect(self) -> Any:
            raise self._exc

    for exc in (ConnectionRefusedError("refused"), TimeoutError("connect timed out")):
        engine = cast(Any, _FailingEngine(exc))
        with pytest.raises(DBError):
            await connect_with_retry(engine, "postgresql")
        with pytest.raises(DBError):
            await execute_standalone(
                engine,
                "postgresql",
                lambda _c: _noop_async(),
                is_write=False,
                is_replica=False,
                idempotent=False,
                emit=lambda *_a, **_kw: None,
                sql_hint="SELECT 1",
                params_hint=None,
                raise_mapped=lambda e, **_kw: (_ for _ in ()).throw(e),
            )


async def _noop_async() -> None:
    return None


async def test_every_after_commit_callback_runs_when_some_fail(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'cb.db'}")))
    ran: list[str] = []

    def fail() -> None:
        ran.append("fail")
        raise RuntimeError("no")

    class _Observer(BaseTransactionObserver):
        def on_commit(self) -> None:
            fail()

    try:
        with pytest.raises(RuntimeError, match="no"):
            async with db.transaction() as tx:
                tx.after_commit(fail)
                tx.after_commit(lambda: ran.append("ok"))
        assert ran == ["fail", "ok"]
        with pytest.raises(ExceptionGroup) as caught:
            async with db.transaction() as tx:
                tx.add_observer(_Observer())
                tx.after_commit(fail)
                tx.after_commit(lambda: ran.append("last"))
        assert len(caught.value.exceptions) == 2
        assert ran[-1] == "last"
        assert not db.in_transaction()
    finally:
        await db.close()


async def test_concurrent_read_then_write_transactions_wait_their_turn(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'lock.db'}")))
    try:
        await db.exec("CREATE TABLE counters (id INTEGER PRIMARY KEY, n INTEGER)")
        await db.table("counters").insert({"id": 1, "n": 0})

        async def bump() -> None:
            async with db.transaction():
                n = await db.table("counters").where("id", 1).lock_for_update().value("n")
                await asyncio.sleep(0.01)
                await db.table("counters").where("id", 1).update({"n": n + 1})

        await asyncio.gather(*(bump() for _ in range(4)))
        assert await db.table("counters").value("n") == 4
    finally:
        await db.close()
