"""Targeted regression tests for all 17 Phase 2a Codex review and live Postgres findings."""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from pydantic import MISSING
from sqlalchemy.exc import DBAPIError

from karu._internal.json import SecretStr, encode_json_str
from karu._internal.scope import current_tx
from karu.config.models import DatabaseConfig
from karu.db import (
    DB,
    ConnectionLostError,
    DBError,
    DialectCapabilityError,
    ForeignKeyViolationError,
    InvalidIdentifierError,
    TransactionConcurrencyError,
    in_transaction,
    open_db,
    validate_identifier,
)
from karu.db import dialect as dialect_mod
from karu.db.dialect import _validate_json_path
from karu.migrate import Migration, Migrator
from karu.schema import Schema, dump_schema, parse_dump_migrations
from karu.schema.ops import verify_pg_index_row
from karu.testing.services import require_postgres


async def _sqlite_file_db(path: Path, **kwargs: Any) -> Any:
    return open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{path}")), **kwargs)


# --- #1 SQLite batch rebuild must preserve ON DELETE CASCADE children ---
async def test_sqlite_batch_rebuild_preserves_cascade_children(tmp_path: Path) -> None:
    db = await _sqlite_file_db(tmp_path / "r01.db")
    try:
        s = Schema(db)
        await s.create(
            "parents",
            lambda t: (t.id(), t.string("name", 50), t.string("drop_me", 50).nullable()),
        )
        await s.create(
            "children",
            lambda t: (
                t.id(),
                t.foreign_id("parent_id").references("parents", "id", on_delete="CASCADE"),
                t.string("label", 50),
            ),
        )
        pid = (
            await db.table("parents").insert({"name": "p1", "drop_me": "bye"}, returning=("id",))
        ).rows[0]["id"]
        await db.table("children").insert({"parent_id": pid, "label": "must-survive"})

        # Standalone alter drops column on parent; child row MUST survive and FK must stay ON.
        await s.alter("parents", lambda t: t.drop_column("drop_me"))
        assert not await s.has_column("parents", "drop_me")
        assert await db.table("children").pluck("label") == ["must-survive"]
        assert await db.scalar("PRAGMA foreign_keys") == 1

        # Inside an active transaction with FK ON, rebuilding referenced table must refuse.
        async with db.transaction():
            with pytest.raises(DialectCapabilityError, match="Cannot safely rebuild SQLite table"):
                await s.alter("parents", lambda t: t.drop_column("name"))
    finally:
        await db.close()


# --- #2 Joined / union updates and deletes must raise ---
async def test_joined_and_union_writes_rejected() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        joined = db.table("users").join("orders", "users.id", "=", "orders.user_id")
        unioned = db.table("users").union(db.table("admins"))
        for q in (joined, unioned):
            with pytest.raises(ValueError, match="do not support update"):
                await q.update({"name": "x"})
            with pytest.raises(ValueError, match="do not support increment"):
                await q.increment("score", 1)
            with pytest.raises(ValueError, match="do not support decrement"):
                await q.decrement("score", 1)
            with pytest.raises(ValueError, match="do not support delete"):
                await q.delete()
    finally:
        await db.close()


# --- #4 Concurrent savepoint task ownership ---
async def test_concurrent_savepoint_task_ownership() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, v TEXT)")
        entered = asyncio.Event()
        release = asyncio.Event()

        async with db.transaction():

            async def _holder() -> None:
                async with db.transaction():
                    entered.set()
                    await release.wait()

            task_a = asyncio.create_task(_holder())
            await entered.wait()

            # Different task touching the same TransactionScope while savepoint is open must fail.
            with pytest.raises(TransactionConcurrencyError):
                await db.scalar("SELECT 1")
            with pytest.raises(TransactionConcurrencyError):
                async with db.transaction():
                    pass

            release.set()
            await task_a
            assert await db.scalar("SELECT 1") == 1
    finally:
        await db.close()


# --- #5 Rollback failure must still reset ContextVar ---
async def test_rollback_failure_resets_tx_context(tmp_path: Path) -> None:
    db = await _sqlite_file_db(tmp_path / "r05.db")
    real_engine = db.primary_engine
    orig_connect = real_engine.connect

    class _BadTx:
        def __init__(self, real: Any) -> None:
            self._real = real
            self.is_active = True

        async def commit(self) -> None:
            await self._real.commit()

        async def rollback(self) -> None:
            raise RuntimeError("boom during rollback")

    class _BadConn:
        def __init__(self, real: Any) -> None:
            self._real = real

        async def get_raw_connection(self) -> Any:
            return await self._real.get_raw_connection()

        async def execution_options(self, **_opts: Any) -> Any:
            return self

        async def begin(self) -> Any:
            return _BadTx(await self._real.begin())

        async def close(self) -> None:
            await self._real.close()

    class _BadEngine:
        async def connect(self) -> Any:
            return _BadConn(await orig_connect())

    try:
        db.primary_engine = cast(Any, _BadEngine())
        with pytest.raises(RuntimeError, match="boom during rollback"):
            async with db.transaction():
                assert in_transaction(db) is True
                raise ValueError("trigger rollback")
        assert current_tx() is None
        assert in_transaction(db) is False
    finally:
        db.primary_engine = real_engine
        await db.close()


# --- #6 Raw reads default retry_safe=False; Query retries only without RawExpr ---
async def test_raw_read_retry_safe_default(tmp_path: Path) -> None:
    db = await _sqlite_file_db(tmp_path / "r06.db")
    await db.exec("CREATE TABLE nums (id INTEGER PRIMARY KEY)")
    real_engine = db.primary_engine
    orig_connect = real_engine.connect
    attempts = 0

    class _FlakyConn:
        def __init__(self, real: Any) -> None:
            self._real = real

        async def get_raw_connection(self) -> Any:
            return await self._real.get_raw_connection()

        async def execute(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise DBAPIError(
                    "SELECT", {}, ConnectionResetError("drop"), connection_invalidated=True
                )
            return await self._real.execute(*args, **kwargs)

        async def invalidate(self, _exc: Any = None) -> None:
            await self._real.invalidate()

        async def close(self) -> None:
            await self._real.close()

    class _FlakyEngine:
        async def connect(self) -> Any:
            return _FlakyConn(await orig_connect())

    try:
        db.primary_engine = cast(Any, _FlakyEngine())
        for fn in (
            lambda: db.select("SELECT 1"),
            lambda: db.select_one("SELECT 1"),
            lambda: db.select_first("SELECT 1"),
            lambda: db.scalar("SELECT 1"),
        ):
            attempts = 0
            with pytest.raises(ConnectionLostError):
                await fn()
            assert attempts == 1

        # Structured Query without RawExpr retries once.
        attempts = 0
        assert await db.table("nums").count() == 0
        assert attempts == 2

        # Structured Query with RawExpr does NOT retry.
        attempts = 0
        with pytest.raises(ConnectionLostError):
            await db.table("nums").where_raw("id > 0").get()
        assert attempts == 1
    finally:
        db.primary_engine = real_engine
        await db.close()


# --- #7 Migrator tracking reads must force writer ---
async def test_migrator_reads_force_writer(tmp_path: Path) -> None:
    p_file = tmp_path / "primary.db"
    r_file = tmp_path / "replica.db"
    cfg = DatabaseConfig(
        url=SecretStr(f"sqlite+aiosqlite:///{p_file}"),
        read_urls=(SecretStr(f"sqlite+aiosqlite:///{r_file}"),),
        sticky=False,
    )
    db = open_db(cfg)
    try:

        async def _m1(s: Schema) -> None:
            await s.create("things", lambda t: t.id())

        migrator = Migrator(db, (Migration("m001_things", _m1),))
        assert await migrator.run() == ["m001_things"]
        # Replica has NO migrations table or stale empty table; status() MUST still see m001_things.
        async with db.read_engines[0].begin() as rconn:
            await rconn.execute(
                sa.text("CREATE TABLE migrations (name TEXT PRIMARY KEY, batch INT, ran_at TEXT)")
            )
        statuses = await migrator.status()
        assert [st.ran for st in statuses] == [True]
        assert await migrator.run() == []
    finally:
        await db.close()


# --- #8 without_foreign_key_constraints is one transaction with checks off ---
async def test_without_fk_constraints_is_one_sqlite_transaction(tmp_path: Path) -> None:
    db = await _sqlite_file_db(tmp_path / "r08.db")
    try:
        s = Schema(db)
        await s.create("p", lambda t: t.id())
        await s.create(
            "c",
            lambda t: (t.id(), t.foreign_id("p_id").references("p", "id")),
        )
        async with s.without_foreign_key_constraints():
            assert await db.scalar("PRAGMA foreign_keys") == 0
            assert db.in_transaction()
            await db.table("c").insert({"p_id": 999})
            await db.table("p").insert({"id": 999})
        assert await db.scalar("PRAGMA foreign_keys") == 1
        assert await db.table("c").count() == 1

        with pytest.raises(LookupError):
            async with s.without_foreign_key_constraints():
                await db.table("c").insert({"p_id": 1000})
                raise LookupError
        assert await db.scalar("PRAGMA foreign_keys") == 1
        assert await db.table("c").count() == 1
    finally:
        await db.close()


# --- #9 Cross-DB nested transactions preserve outer transaction ---
async def test_cross_db_nested_transactions_preserved() -> None:
    db_a = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    db_b = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        async with db_a.transaction():
            assert db_a.in_transaction() is True
            assert in_transaction(db_a) is True
            async with db_b.transaction():
                assert db_a.in_transaction() is True
                assert db_b.in_transaction() is True
                assert in_transaction(db_a) is True
                assert in_transaction(db_b) is True
            assert db_a.in_transaction() is True
            assert db_b.in_transaction() is False
        assert db_a.in_transaction() is False
        assert db_b.in_transaction() is False
    finally:
        await db_a.close()
        await db_b.close()


# --- #10 Heterogeneous bulk insert/upsert rejected ---
async def test_heterogeneous_bulk_rows_rejected() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, a TEXT, b TEXT)")
        with pytest.raises(ValueError, match="same set of columns"):
            await db.table("items").insert_many([{"a": "1"}, {"a": "2", "b": "extra"}])
        with pytest.raises(ValueError, match="same set of columns"):
            await db.table("items").upsert(
                [{"a": "1"}, {"a": "2", "b": "extra"}], conflict_cols=("a",)
            )
    finally:
        await db.close()


# --- #11 Schema dump preserves migration baseline ---
async def test_schema_dump_skips_baselined_migrations() -> None:
    ran: list[str] = []

    async def _m1(s: Schema) -> None:
        ran.append("m1")
        await s.create("alpha", lambda t: t.id())

    async def _m2(s: Schema) -> None:
        ran.append("m2")
        await s.create("beta", lambda t: t.id())

    m1, m2 = Migration("m001_alpha", _m1), Migration("m002_beta", _m2)
    src = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    dst = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        assert await Migrator(src, (m1,)).run() == ["m001_alpha"]
        dump = await dump_schema(src)
        assert parse_dump_migrations(dump) == ["m001_alpha"]
        ran.clear()
        applied = await Migrator(dst, (m1, m2), schema_dump=dump).run()
        assert applied == ["m002_beta"]
        assert ran == ["m2"]
        assert await Schema(dst).has_table("alpha")
        assert await Schema(dst).has_table("beta")
    finally:
        await src.close()
        await dst.close()


# --- #12 Untyped SQLite datetime/Decimal under -Werror ---
async def test_sqlite_datetime_and_decimal_no_warnings() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await Schema(db).create(
            "ledger",
            lambda t: (
                t.id(),
                t.decimal("amount", precision=12, scale=2),
                t.string("exact_amount", 64),
                t.timestamp_tz("recorded_at"),
            ),
        )
        amt = Decimal("12345.67")
        exact = Decimal("1234567890.1234567891")
        ts = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
        await db.table("ledger").insert({"amount": amt, "exact_amount": exact, "recorded_at": ts})
        await db.table("ledger").insert_many(
            [{"amount": Decimal("1.50"), "exact_amount": Decimal("1.50"), "recorded_at": ts}]
        )
        found = await db.table("ledger").where("exact_amount", exact).first()
        assert found is not None
        assert Decimal(str(found["amount"])) == amt
        assert found["exact_amount"] == "1234567890.1234567891"
        assert await db.table("ledger").where_date("recorded_at", date(2026, 6, 15)).count() == 2
    finally:
        await db.close()


# --- #13 JSON refusal markers on dictionary keys ---
def test_json_refuses_secret_and_hidden_dict_keys() -> None:
    class _RefusedKey:
        __karu_refuse_json__: ClassVar[bool] = True

    class _HiddenKey:
        __karu_hidden__: ClassVar[bool] = True

    with pytest.raises(TypeError, match="secret dict key"):
        encode_json_str({SecretStr("s3cr3t"): "v"})
    with pytest.raises(TypeError, match="secret dict key"):
        encode_json_str({_RefusedKey(): "v"})
    with pytest.raises(TypeError, match="hidden dict key"):
        encode_json_str({_HiddenKey(): "v"})


# --- #14 CancelledError and app exceptions pass through untouched ---
async def test_cancelled_and_app_exceptions_not_swallowed() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        await db.table("items").insert({"id": 1})

        with pytest.raises(asyncio.CancelledError):
            async with db.cursor("SELECT id FROM items") as it:
                async for _ in it:
                    raise asyncio.CancelledError("stop")

        with pytest.raises(ValueError, match="consumer boom"):
            async with db.cursor("SELECT id FROM items") as it:
                async for _ in it:
                    raise ValueError("consumer boom")

        async with db.transaction():
            with pytest.raises(asyncio.CancelledError):
                async with db.cursor("SELECT id FROM items") as it:
                    async for _ in it:
                        raise asyncio.CancelledError("tx stop")
    finally:
        await db.close()


# --- #15 Postgres concurrent index verification ---
def test_verify_pg_index_row_rejects_invalid_and_mismatched() -> None:
    with pytest.raises(DBError, match="not created"):
        verify_pg_index_row("idx_a", "users", False, None)
    with pytest.raises(DBError, match="INVALID"):
        verify_pg_index_row(
            "idx_a",
            "users",
            False,
            {"indisvalid": False, "indisunique": False, "table_name": "users"},
        )
    with pytest.raises(DBError, match="belongs to table"):
        verify_pg_index_row(
            "idx_a",
            "users",
            False,
            {"indisvalid": True, "indisunique": False, "table_name": "other"},
        )
    with pytest.raises(DBError, match="uniqueness mismatch"):
        verify_pg_index_row(
            "idx_a",
            "users",
            True,
            {"indisvalid": True, "indisunique": False, "table_name": "users"},
        )
    verify_pg_index_row(
        "idx_a", "users", True, {"indisvalid": True, "indisunique": True, "table_name": "users"}
    )


# --- #16 No global counter, immutable currency map, fullmatch identifier check ---
def test_no_global_counter_immutable_currency_and_fullmatch() -> None:
    number_format_mod = importlib.import_module("karu.number.format")
    assert not hasattr(dialect_mod, "_PARAM_COUNTER")
    with pytest.raises(TypeError):
        cast(Any, number_format_mod._CURRENCY_SYMBOLS)["ZZZ"] = "Z"
    with pytest.raises(InvalidIdentifierError):
        validate_identifier("users\n")
    with pytest.raises(InvalidIdentifierError):
        _validate_json_path("role\n")


# --- #17 Live PostgreSQL 17 where_date + without_foreign_key_constraints + concurrent index ---
async def test_live_postgres_where_date_and_schema_guards() -> None:
    pg_url = require_postgres()
    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        s = Schema(db)
        await s.drop_if_exists("reg_events")
        await s.create(
            "reg_events",
            lambda t: (t.id(), t.string("code", 40), t.timestamp_tz("occurred_at")),
        )
        await db.table("reg_events").insert_many(
            [
                {"code": "e1", "occurred_at": datetime(2026, 3, 1, 10, 0, tzinfo=UTC)},
                {"code": "e2", "occurred_at": datetime(2026, 3, 2, 10, 0, tzinfo=UTC)},
            ]
        )
        assert await db.table("reg_events").where_date("occurred_at", "2026-03-01").pluck(
            "code"
        ) == ["e1"]
        assert await db.table("reg_events").where_date("occurred_at", date(2026, 3, 2)).pluck(
            "code"
        ) == ["e2"]
        assert await db.table("reg_events").where_date(
            "occurred_at", datetime(2026, 3, 1, 23, 59, tzinfo=UTC)
        ).pluck("code") == ["e1"]
        with pytest.raises(ValueError):
            await db.table("reg_events").where_date("occurred_at", "not-a-date").get()

        await s.alter(
            "reg_events",
            lambda t: t.index(("code",), name="idx_reg_events_code_conc", online=True),
        )
        assert any(i["name"] == "idx_reg_events_code_conc" for i in await s.indexes("reg_events"))
        await s.drop_if_exists("reg_events")
    finally:
        await db.close()


async def test_sqlite_restricted_delete_is_a_foreign_key_violation(tmp_path: Path) -> None:
    db = await _sqlite_file_db(tmp_path / "restrict.db")
    try:
        await db.exec("CREATE TABLE p (id INTEGER PRIMARY KEY)")
        await db.exec("CREATE TABLE c (p_id INTEGER REFERENCES p(id) ON DELETE RESTRICT)")
        await db.table("p").insert({"id": 1})
        await db.table("c").insert({"p_id": 1})
        with pytest.raises(ForeignKeyViolationError):
            await db.table("p").where("id", 1).delete()
    finally:
        await db.close()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_partial_index_condition_is_used_as_written(backend: str, tmp_path: Path) -> None:
    online = backend == "postgres"
    if online:
        db = open_db(DatabaseConfig(url=SecretStr(require_postgres())))
        listing = "SELECT indexdef AS sql FROM pg_indexes WHERE indexname = 'idx_reg_colon'"
    else:
        db = await _sqlite_file_db(tmp_path / "partial.db")
        listing = "SELECT sql FROM sqlite_master WHERE name = 'idx_reg_colon'"
    schema = Schema(db)
    try:
        await schema.drop_if_exists("reg_colon")
        await schema.create("reg_colon", lambda t: (t.id(), t.string("path", 40)))
        await schema.alter(
            "reg_colon",
            lambda t: t.index(
                ("path",), name="idx_reg_colon", where="path LIKE ':tmp%'", online=online
            ),
        )
        rows = await db.select(listing)
        assert "':tmp%'" in rows[0]["sql"]
    finally:
        await schema.drop_if_exists("reg_colon")
        await db.close()


async def test_a_dropped_new_connection_is_retried_once() -> None:
    from karu.db.engine import open_connection

    attempts: list[int] = []

    class _Engine:
        def __init__(self, failures: int) -> None:
            self._failures = failures

        async def connect(self) -> str:
            attempts.append(1)
            if len(attempts) <= self._failures:
                raise ConnectionResetError("server closed the connection")
            return "connection"

    assert await open_connection(cast(Any, _Engine(1)), "postgresql") == cast(Any, "connection")
    attempts.clear()
    with pytest.raises(ConnectionLostError):
        await open_connection(cast(Any, _Engine(9)), "postgresql")
    assert len(attempts) == 2


async def test_enum_members_as_column_defaults(tmp_path: Path) -> None:
    class Status(IntEnum):
        DRAFT = 1

    class Kind(StrEnum):
        POST = "post"

    db = await _sqlite_file_db(tmp_path / "defaults.db")
    try:
        await Schema(db).create(
            "posts",
            lambda t: (
                t.id(),
                t.integer("status").default(Status.DRAFT),
                t.string("kind").default(Kind.POST),
            ),
        )
        await db.exec("INSERT INTO posts (id) VALUES (1)")
        row = await db.table("posts").first()
        assert (row["status"], row["kind"]) == (1, "post")
    finally:
        await db.close()


async def test_optional_filters_skip_a_field_left_out_of_the_form(tmp_path: Path) -> None:
    db = await _sqlite_file_db(tmp_path / "filters.db")
    try:
        await Schema(db).create("posts", lambda t: (t.id(), t.string("title")))
        await db.table("posts").insert({"title": "a"})
        query = db.table("posts")
        for skipped in (
            query.where_contains_if("title", MISSING),
            query.where_eq_if("title", MISSING),
            query.when(MISSING, lambda q: q.where("title", MISSING)),
        ):
            assert len(await skipped.get()) == 1
    finally:
        await db.close()


async def test_strip_replicas_disposes_owned_replicas() -> None:
    primary, first, second = AsyncMock(), AsyncMock(), AsyncMock()
    memory = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    db = DB(primary, memory.dialect, read_engines=(first, second))
    db.strip_replicas()
    assert db.read_engines == ()
    await db.close()
    await memory.close()
    for engine in (primary, first, second):
        engine.dispose.assert_awaited_once()
