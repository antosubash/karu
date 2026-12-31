"""Comprehensive tests for karu.db (Phase 2a Slice 2a-2)."""

from __future__ import annotations

import dataclasses
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from pydantic import MISSING
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError

from karu._internal.json import SecretStr
from karu._internal.scope import after_commit, current_tx, enter_unit
from karu.config.models import DatabaseConfig
from karu.db import (
    JSON,
    BaseTransactionObserver,
    ConnectionLostError,
    DBError,
    DialectCapabilityError,
    ForeignKeyViolationError,
    InvalidIdentifierError,
    MultipleRowsError,
    NotFoundError,
    NotNullViolationError,
    PostgresDialect,
    QueryEvent,
    TransactionConcurrencyError,
    UniqueViolationError,
    Vector,
    in_transaction,
    is_connection_lost,
    normalize_db_url,
    observe_transaction,
    open_db,
    raw,
    translate_db_error,
    validate_identifier,
    values,
    writer,
)


async def _make_memory_db(**kwargs: Any) -> Any:
    cfg = DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:"))
    db = open_db(cfg, **kwargs)
    await db.exec(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            age INTEGER,
            score REAL DEFAULT 0,
            meta TEXT,
            created_at TEXT DEFAULT '2025-05-01T10:00:00Z'
        )
        """
    )
    await db.exec(
        """
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            amount TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
        )
        """
    )
    return db


async def test_crud_and_immutable_query_cloning() -> None:
    db = await _make_memory_db()
    try:
        r1 = await db.table("users").insert(
            {"name": "Alice", "email": "alice@example.com", "age": 30, "score": 10.5},
            returning=("id", "name"),
        )
        assert r1.rowcount == 1
        assert r1.rows[0]["name"] == "Alice"

        await db.table("users").insert_many(
            [
                {"name": "Bob", "email": "bob@example.com", "age": 22, "score": 5.0},
                {"name": "Carol", "email": "carol@example.com", "age": 40, "score": 20.0},
            ]
        )

        base = db.table("users")
        adults = base.where("age", ">=", 30).order_by("age", "asc")
        seniors = adults.where("age", ">=", 40)

        assert len(await base.get()) == 3
        assert [u["name"] for u in await adults.get()] == ["Alice", "Carol"]
        assert [u["name"] for u in await seniors.get()] == ["Carol"]

        updated = await db.table("users").where("name", "Bob").update({"age": 23})
        assert updated == 1
        assert await db.table("users").where("name", "Bob").value("age") == 23

        await db.table("users").where("name", "Bob").increment("score", 3.5, {"age": 24})
        bob = await db.table("users").where("name", "Bob").sole()
        assert bob["score"] == 8.5
        assert bob["age"] == 24

        await db.table("users").where("name", "Bob").decrement("score", 1.5)
        assert await db.table("users").where("name", "Bob").value("score") == 7.0

        deleted = await db.table("users").where("name", "Bob").delete()
        assert deleted == 1
        assert await db.table("users").count() == 2
    finally:
        await db.close()


async def test_where_variants_and_like_escaping() -> None:
    db = await _make_memory_db()
    try:
        await db.table("users").insert_many(
            [
                {
                    "name": "100% pure",
                    "email": "p1@example.com",
                    "age": 20,
                    "meta": JSON({"role": "admin", "tier": 2}).to_db_value(),
                    "created_at": "2025-05-01T09:00:00Z",
                },
                {
                    "name": "a_b literal",
                    "email": "p2@example.com",
                    "age": 35,
                    "meta": JSON({"role": "user", "tier": 1}).to_db_value(),
                    "created_at": "2025-05-02T09:00:00Z",
                },
                {
                    "name": "axb decoy",
                    "email": "p3@example.com",
                    "age": None,
                    "meta": JSON({"role": "user", "tier": 3}).to_db_value(),
                    "created_at": "2025-05-03T09:00:00Z",
                },
            ]
        )

        # Escaping % and _
        pct = await db.table("users").where_contains("name", "100%").pluck("email")
        assert pct == ["p1@example.com"]
        und = await db.table("users").where_contains("name", "a_b").pluck("email")
        assert und == ["p2@example.com"]
        assert await db.table("users").where_contains_if("name", "").count() == 3
        assert await db.table("users").where_contains_if("name", None).count() == 3
        assert await db.table("users").where_eq_if("age", None).count() == 3
        assert await db.table("users").where_eq_if("age", 20).count() == 1

        # OR, NULL, BETWEEN, WHEN, RAW, JSON, DATE
        or_emails = (
            await db.table("users")
            .where("age", 20)
            .or_where("email", "p3@example.com")
            .order_by("email")
            .pluck("email")
        )
        assert or_emails == ["p1@example.com", "p3@example.com"]
        assert await db.table("users").where_null("age").pluck("email") == ["p3@example.com"]
        assert await db.table("users").where_not_null("age").count() == 2
        assert await db.table("users").where_between("age", 18, 30).pluck("email") == [
            "p1@example.com"
        ]
        assert await db.table("users").when(False, lambda q: q.where("age", 20)).count() == 3
        assert await db.table("users").when(True, lambda q: q.where("age", 20)).count() == 1
        assert await db.table("users").where_raw("age > :min_age", {"min_age": 30}).count() == 1
        assert await db.table("users").where_json("meta", "role", "admin").pluck("email") == [
            "p1@example.com"
        ]
        assert await db.table("users").where_date("created_at", "2025-05-02").pluck("email") == [
            "p2@example.com"
        ]

        # Large IN (>600 items) chunked cleanly on SQLite
        p1_id = await db.table("users").where("email", "p1@example.com").value("id")
        big_ids = [*range(1000, 1650), p1_id]
        assert await db.table("users").where_in("id", big_ids).pluck("email") == ["p1@example.com"]
        assert len(await db.table("users").where_not_in("id", big_ids).get()) == 2
        assert await db.table("users").where_in("id", []).get() == []
        assert await db.table("users").where_not_in("id", []).count() == 3

        # EXISTS / NOT EXISTS
        await db.table("orders").insert({"user_id": p1_id, "amount": "19.99"})
        sub = db.table("orders").where(raw("orders.user_id = users.id"))
        assert await db.table("users").where_exists(sub).pluck("email") == ["p1@example.com"]
        assert len(await db.table("users").where_not_exists(sub).get()) == 2
    finally:
        await db.close()


async def test_joins_unions_aggregates_chunk_cursor_upsert() -> None:
    db = await _make_memory_db()
    try:
        u1 = (
            await db.table("users").insert(
                {"name": "Alice", "email": "a@ex.com", "age": 30, "score": 10}, returning=("id",)
            )
        ).rows[0]["id"]
        u2 = (
            await db.table("users").insert(
                {"name": "Bob", "email": "b@ex.com", "age": 20, "score": 20}, returning=("id",)
            )
        ).rows[0]["id"]
        await db.table("orders").insert_many(
            [
                {"user_id": u1, "amount": "12.50"},
                {"user_id": u1, "amount": "7.50"},
            ]
        )

        joined = (
            await db.table("users")
            .select("users.name", "orders.amount")
            .join("orders", "users.id", "=", "orders.user_id")
            .get()
        )
        assert len(joined) == 2
        left_joined = (
            await db.table("users")
            .select("users.name", "orders.amount")
            .left_join("orders", "users.id", "=", "orders.user_id")
            .get()
        )
        assert len(left_joined) == 3

        q1 = db.table("users").select("name").where("id", u1)
        q2 = db.table("users").select("name").where("id", u2)
        assert len(await q1.union(q2).get()) == 2
        assert len(await q1.union_all(q1).get()) == 2

        grouped = (
            await db.table("orders")
            .select("user_id", raw("COUNT(*) AS cnt"))
            .group_by("user_id")
            .having("user_id", "=", u1)
            .get()
        )
        assert grouped[0]["cnt"] == 2

        assert (
            await db.table("users").latest("age").first()
            == await db.table("users").where("id", u1).first()
        )
        assert (
            await db.table("users").oldest("age").first()
            == await db.table("users").where("id", u2).first()
        )
        assert await db.table("users").limit(1).without_limit().count() == 2
        assert await db.table("users").limit(1).offset(1).count() == 2  # count ignores limit
        assert await db.table("users").exists() is True
        assert await db.table("users").sum("score") == 30
        assert await db.table("users").avg("score") == 15
        assert await db.table("users").min("age") == 20
        assert await db.table("users").max("age") == 30

        # chunk + streaming cursor
        seen_batches: list[int] = []
        await db.table("users").order_by("id").chunk(1, lambda b: seen_batches.append(len(b)))
        assert seen_batches == [1, 1]

        streamed: list[str] = []
        async with db.table("users").order_by("id").cursor() as it:
            async for row in it:
                streamed.append(row["name"])
        assert streamed == ["Alice", "Bob"]

        # upsert: do_update and do_nothing
        res = await db.table("users").upsert(
            [{"name": "Alice2", "email": "a@ex.com", "age": 31}],
            conflict_cols=("email",),
            update_cols=("name", "age"),
            returning=("name", "age"),
        )
        assert res.rows[0]["name"] == "Alice2"
        await db.table("users").upsert(
            [{"name": "Ignored", "email": "a@ex.com", "age": 99}],
            conflict_cols=("email",),
        )
        assert await db.table("users").where("email", "a@ex.com").value("name") == "Alice2"
    finally:
        await db.close()


async def test_errors_and_identifier_validation() -> None:
    db = await _make_memory_db()
    try:
        with pytest.raises(NotFoundError) as nf:
            await db.table("users").where("email", "missing@ex.com").sole()
        assert nf.value.status_code == 404

        await db.table("users").insert({"name": "A", "email": "dup@ex.com"})
        with pytest.raises(UniqueViolationError) as uv:
            await db.table("users").insert({"name": "B", "email": "dup@ex.com"})
        assert uv.value.status_code == 409

        await db.table("users").insert({"name": "C", "email": "c@ex.com"})
        with pytest.raises(MultipleRowsError):
            await db.table("users").sole()

        with pytest.raises(ForeignKeyViolationError):
            await db.table("orders").insert({"user_id": 99999, "amount": "1.00"})

        with pytest.raises(NotNullViolationError):
            await db.table("users").insert({"name": None, "email": "nn@ex.com"})

        with pytest.raises(InvalidIdentifierError):
            validate_identifier("users; DROP TABLE users;--")
        with pytest.raises(InvalidIdentifierError):
            db.table("users; DROP TABLE users")
        with pytest.raises(InvalidIdentifierError):
            db.table("users").where("id = 1 OR 1=1 --", 1)
        with pytest.raises(DialectCapabilityError):
            normalize_db_url("mysql://localhost/app")
    finally:
        await db.close()


async def test_sqlite_file_pragmas_and_transactional_ddl(tmp_path: Path) -> None:
    db_file = tmp_path / "karu_test.db"
    cfg = DatabaseConfig(url=SecretStr(f"sqlite:///{db_file}"))
    db = open_db(cfg)
    try:
        assert await db.scalar("PRAGMA journal_mode") == "wal"
        assert await db.scalar("PRAGMA foreign_keys") == 1
        assert await db.scalar("PRAGMA busy_timeout") == 5000

        # Transactional DDL rolls back cleanly on SQLite.
        with pytest.raises(RuntimeError, match="abort ddl"):
            async with db.transaction():
                await db.exec("CREATE TABLE ephemeral_tbl (id INTEGER PRIMARY KEY)")
                raise RuntimeError("abort ddl")
        exists = await db.scalar(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='ephemeral_tbl'"
        )
        assert exists is None
    finally:
        await db.close()


async def test_savepoints_after_commit_and_observers() -> None:
    db = await _make_memory_db()
    events: list[str] = []
    cb_tx_state: list[bool] = []

    class RecordingObserver(BaseTransactionObserver):
        def on_commit(self) -> None:
            events.append("commit")

        def on_rollback(self) -> None:
            events.append("rollback")

        def on_savepoint(self) -> None:
            events.append("savepoint")

        def on_release(self) -> None:
            events.append("release")

    try:
        async with db.transaction():
            assert in_transaction(db) is True
            observe_transaction(RecordingObserver(), db)
            await db.table("users").insert({"name": "Outer", "email": "outer@ex.com"})
            after_commit(
                lambda: (events.append("outer_cb"), cb_tx_state.append(current_tx() is None))
            )

            # Inner rollback discards inner callback and inner row.
            with pytest.raises(RuntimeError, match="inner fail"):
                async with db.transaction():
                    await db.table("users").insert({"name": "Dropped", "email": "drop@ex.com"})
                    after_commit(lambda: events.append("dropped_cb"))
                    raise RuntimeError("inner fail")

            # Inner commit merges callback up to outer.
            async with db.transaction():
                await db.table("users").insert({"name": "Kept", "email": "kept@ex.com"})
                after_commit(lambda: events.append("kept_cb"))

            assert "outer_cb" not in events
            assert "kept_cb" not in events

        assert in_transaction(db) is False
        assert cb_tx_state == [True]
        assert events == [
            "savepoint",
            "rollback",
            "savepoint",
            "release",
            "commit",
            "outer_cb",
            "kept_cb",
        ]
        assert sorted(await db.table("users").pluck("email")) == ["kept@ex.com", "outer@ex.com"]
    finally:
        await db.close()


async def test_transaction_concurrency_guard() -> None:
    db = await _make_memory_db()
    try:
        async with db.transaction() as tx:
            with tx.acquire_guard(), pytest.raises(TransactionConcurrencyError):
                await db.scalar("SELECT 1")
    finally:
        await db.close()


async def test_lost_connection_retry_policy(tmp_path: Path) -> None:
    db_file = tmp_path / "retry.db"
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{db_file}")))
    await db.exec(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE
        )
        """
    )
    real_engine = db.primary_engine
    try:
        attempts = 0
        orig_connect = real_engine.connect

        class _FlakyConn:
            def __init__(self, real: Any) -> None:
                self._real = real

            async def execution_options(self, **_opts: Any) -> Any:
                return self

            async def get_raw_connection(self) -> Any:
                return await self._real.get_raw_connection()

            async def execute(self, *args: Any, **kwargs: Any) -> Any:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise DBAPIError(
                        "SELECT 1",
                        {},
                        ConnectionResetError("broken pipe"),
                        connection_invalidated=True,
                    )
                return await self._real.execute(*args, **kwargs)

            def begin(self) -> Any:
                return self._real.begin()

            async def invalidate(self, _exc: Any = None) -> None:
                await self._real.invalidate()

            async def close(self) -> None:
                await self._real.close()

        class _FlakyEngine:
            async def connect(self) -> Any:
                return _FlakyConn(await orig_connect())

        db.primary_engine = cast(Any, _FlakyEngine())

        # Raw reads default to retry_safe=False and do NOT replay side effects.
        attempts = 0
        with pytest.raises(ConnectionLostError):
            await db.scalar("SELECT 42")
        assert attempts == 1

        # Opt-in retry_safe=True retries once and succeeds.
        attempts = 0
        assert await db.scalar("SELECT 42", retry_safe=True) == 42
        assert attempts == 2

        # Normal write does NOT retry and raises ConnectionLostError immediately.
        attempts = 0
        with pytest.raises(ConnectionLostError):
            await db.exec("INSERT INTO users (name, email) VALUES ('W1', 'w1@ex.com')")
        assert attempts == 1

        # idempotent=True write retries once and succeeds.
        attempts = 0
        await db.exec(
            "INSERT INTO users (name, email) VALUES ('W2', 'w2@ex.com')",
            idempotent=True,
        )
        assert attempts == 2

        # Inside active transaction, NEVER retries.
        db.primary_engine = cast(Any, _FlakyEngine())
        async with db.transaction():
            attempts = 0
            with pytest.raises(ConnectionLostError):
                await db.scalar("SELECT 1")
            assert attempts == 1
    finally:
        db.primary_engine = real_engine
        await db.close()


async def test_replica_routing_sticky_writes_and_writer_override(tmp_path: Path) -> None:
    p_file = tmp_path / "primary.db"
    r_file = tmp_path / "replica.db"
    events: list[QueryEvent] = []
    cfg = DatabaseConfig(
        url=SecretStr(f"sqlite:///{p_file}"),
        read_urls=(SecretStr(f"sqlite:///{r_file}"),),
        sticky=True,
    )
    db = open_db(cfg, query_listeners=[events.append])
    try:
        # Prepare both files directly on their engines.
        for eng, marker in ((db.primary_engine, "primary"), (db.read_engines[0], "replica")):
            async with eng.begin() as conn:
                await conn.execute(sa.text("CREATE TABLE info (src TEXT)"))
                await conn.execute(sa.text("INSERT INTO info (src) VALUES (:s)"), {"s": marker})

        class _DummyApp:
            clock = None
            error_reporter = None

        async with enter_unit(_DummyApp(), with_finish=False):
            # Initial read hits replica.
            assert await db.table("info").value("src") == "replica"
            assert events[-1].is_replica is True

            # writer() forces primary without mutating sticky state.
            with writer(db):
                assert await db.table("info").value("src") == "primary"
                assert events[-1].is_replica is False
            assert await db.table("info").value("src") == "replica"

            # After a write, UnitScope becomes sticky and subsequent reads hit primary.
            await db.table("info").insert({"src": "primary2"})
            assert await db.table("info").where("src", "primary").value("src") == "primary"
            assert events[-1].is_replica is False
    finally:
        await db.close()


async def test_json_vector_and_decimal() -> None:
    @dataclasses.dataclass
    class Patch:
        name: str
        bio: str | MISSING = MISSING
        meta: JSON[dict[str, Any]] = dataclasses.field(default_factory=lambda: JSON({"a": 1}))
        _karu_internal: str = "skip"

    extracted = values(Patch(name="Ada", meta=JSON({"ok": True, "omit": MISSING})))
    assert extracted == {"name": "Ada", "meta": '{"ok":true}'}

    with pytest.raises(TypeError, match="secret"):
        JSON({"token": SecretStr("top-secret")}).to_db_value()

    vec = Vector.parse("[1.0, 2.5, -3]")
    assert vec.dimensions == 3
    assert vec.to_pg_literal() == "[1.0,2.5,-3.0]"
    with pytest.raises(ValueError, match="finite"):
        Vector((1.0, float("nan")))

    db = await _make_memory_db()
    try:
        await db.table("orders").insert(
            {
                "user_id": (
                    await db.table("users").insert(
                        {"name": "D", "email": "d@ex.com"}, returning=("id",)
                    )
                ).rows[0]["id"],
                "amount": str(Decimal("12.340")),
            }
        )
        assert Decimal(await db.table("orders").value("amount")) == Decimal("12.340")
    finally:
        await db.close()


def test_postgres_dialect_and_error_translation() -> None:
    pg = PostgresDialect()
    col = sa.column("id")
    in_pred = pg.build_in_predicate(col, [1, 2, 3])
    compiled_in = str(sa.select(col).where(in_pred).compile(dialect=postgresql.dialect()))
    assert "= ANY (" in compiled_in

    not_in_pred = pg.build_in_predicate(col, ["a", "b"], negate=True)
    compiled_not_in = str(sa.select(col).where(not_in_pred).compile(dialect=postgresql.dialect()))
    assert "NOT (id = ANY (" in compiled_not_in

    jp = pg.build_json_extract(sa.column("meta"), "user.role")
    compiled_jp = str(sa.select(col).where(jp == "admin").compile(dialect=postgresql.dialect()))
    assert "jsonb_extract_path_text" in compiled_jp

    assert normalize_db_url("postgres://u:p@h/db") == (
        "postgresql+psycopg://u:p@h/db",
        "postgresql",
    )
    assert normalize_db_url("postgresql://u:p@h/db") == (
        "postgresql+psycopg://u:p@h/db",
        "postgresql",
    )

    class _FakePGOrigError(Exception):
        def __init__(self, msg: str, sqlstate: str) -> None:
            super().__init__(msg)
            self.sqlstate = sqlstate

    assert isinstance(
        translate_db_error(DBAPIError("x", {}, _FakePGOrigError("dup", "23505")), "postgresql"),
        UniqueViolationError,
    )
    assert isinstance(
        translate_db_error(DBAPIError("x", {}, _FakePGOrigError("fk", "23503")), "postgresql"),
        ForeignKeyViolationError,
    )
    assert isinstance(  # for ON DELETE RESTRICT, since PostgreSQL 18
        translate_db_error(DBAPIError("x", {}, _FakePGOrigError("fk", "23001")), "postgresql"),
        ForeignKeyViolationError,
    )
    assert isinstance(
        translate_db_error(DBAPIError("x", {}, _FakePGOrigError("nn", "23502")), "postgresql"),
        NotNullViolationError,
    )
    assert is_connection_lost(_FakePGOrigError("terminating", "57P01")) is True
    assert is_connection_lost(RuntimeError("consuming input failed: EOF")) is True
    assert isinstance(translate_db_error(RuntimeError("generic"), "sqlite"), DBError)
    assert time.monotonic() > 0


async def test_sqlite_standalone_reads_skip_begin(tmp_path: Path) -> None:
    from sqlalchemy import event

    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'reads.db'}")))
    try:
        await db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
        await db.table("items").insert({"name": "alpha"})

        seen: list[str] = []

        def _record(_conn: Any, _cur: Any, stmt: str, _params: Any, _ctx: Any, _many: bool) -> None:
            seen.append(stmt.strip())

        event.listen(db.primary_engine.sync_engine, "before_cursor_execute", _record)
        try:
            row = await db.table("items").where("id", 1).first()
            assert row is not None and row["name"] == "alpha"
            assert not any(s.upper().startswith("BEGIN") for s in seen)

            seen.clear()
            await db.table("items").insert({"name": "beta"})
            assert any(s.upper() == "BEGIN IMMEDIATE" for s in seen)

            seen.clear()
            async with db.transaction():
                assert await db.table("items").count() == 2
            assert any(s.upper() == "BEGIN IMMEDIATE" for s in seen)
        finally:
            event.remove(db.primary_engine.sync_engine, "before_cursor_execute", _record)
    finally:
        await db.close()


async def test_idle_pre_ping_skips_hot_and_replaces_stale_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from karu.db import engine as engine_mod

    now = [100.0]

    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'ping.db'}")))
    try:
        engine_mod._configure_idle_pre_ping(
            db.primary_engine, idle_seconds=10.0, clock=lambda: now[0]
        )
        dialect = db.primary_engine.sync_engine.dialect
        ping_results = [True, False]
        pings = 0

        def fake_do_ping(_conn: Any) -> bool:
            nonlocal pings
            pings += 1
            return ping_results.pop(0) if ping_results else True

        monkeypatch.setattr(dialect, "do_ping", fake_do_ping)

        # 1. Fresh connection checkout skips pre-ping.
        async with db.primary_engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT 1"))).scalar_one() == 1
        assert pings == 0

        # 2. Hot reuse (< idle_seconds) skips pre-ping.
        now[0] += 5.0
        async with db.primary_engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT 1"))).scalar_one() == 1
        assert pings == 0

        # 3. Idle connection (>= idle_seconds) runs do_ping and stays healthy when True.
        now[0] += 15.0
        async with db.primary_engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT 1"))).scalar_one() == 1
        assert pings == 1

        # 4. Dead idle connection (do_ping -> False) invalidates and seamlessly reconnects.
        now[0] += 15.0
        async with db.primary_engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT 1"))).scalar_one() == 1
        assert pings == 2

        # 5. Disconnect exception raised by do_ping invalidates and reconnects too.
        def failing_do_ping(_conn: Any) -> bool:
            nonlocal pings
            pings += 1
            raise ConnectionResetError("server closed connection")

        monkeypatch.setattr(dialect, "do_ping", failing_do_ping)
        monkeypatch.setattr(
            dialect, "is_disconnect", lambda exc, _conn, _cur: isinstance(exc, ConnectionResetError)
        )
        now[0] += 15.0
        async with db.primary_engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT 1"))).scalar_one() == 1
        assert pings == 3
    finally:
        await db.close()


async def test_postgres_standalone_reads_use_autocommit() -> None:
    import os

    from karu.db.engine import _standalone_read_conn

    calls: list[dict[str, Any]] = []

    class _StubConn:
        async def execution_options(self, **kw: Any) -> Any:
            calls.append(kw)
            return self

    stub: Any = _StubConn()
    await _standalone_read_conn(stub, "postgresql", retry=False)
    assert calls == []
    await _standalone_read_conn(stub, "postgresql", retry=True)
    assert calls == [{"isolation_level": "AUTOCOMMIT"}]

    pg_url = os.environ.get("KARU_TEST_POSTGRES_URL")
    if not pg_url:
        return

    from karu.testing import postgres_schema

    async with postgres_schema() as schema_url:
        db = open_db(DatabaseConfig(url=SecretStr(schema_url)))
        try:
            await db.exec("CREATE TABLE ac_items (id SERIAL PRIMARY KEY, name TEXT)")
            await db.table("ac_items").insert({"name": "alpha"})

            autocommit_seen: list[bool] = []
            from sqlalchemy import event

            def _record(
                conn: Any, _cur: Any, stmt: str, _params: Any, _ctx: Any, _many: bool
            ) -> None:
                if "ac_items" in stmt:
                    autocommit_seen.append(bool(conn.connection.driver_connection.autocommit))

            event.listen(db.primary_engine.sync_engine, "before_cursor_execute", _record)
            try:
                row = await db.table("ac_items").where("name", "alpha").first()
                assert row is not None and row["name"] == "alpha"
                assert autocommit_seen == [True]

                # Subsequent transaction on the same pooled connection must NOT be autocommit.
                autocommit_seen.clear()
                with pytest.raises(RuntimeError, match="boom"):
                    async with db.transaction():
                        await db.table("ac_items").insert({"name": "rolled-back"})
                        raise RuntimeError("boom")
                assert autocommit_seen == [False]
                assert await db.table("ac_items").count() == 1
            finally:
                event.remove(db.primary_engine.sync_engine, "before_cursor_execute", _record)
        finally:
            await db.close()


def test_query_clone_preserves_all_fields_and_subclass() -> None:
    from dataclasses import dataclass, fields

    from karu.db.query import Query

    base = Query(db=None, table_name="items").where("id", 1).order_by("id").limit(5).offset(2)
    cloned = base.use_writer()
    assert cloned is not base
    for f in fields(Query):
        expected = True if f.name == "_force_writer" else getattr(base, f.name)
        assert getattr(cloned, f.name) == expected

    @dataclass(frozen=True, slots=True)
    class SubQuery(Query):
        tag: str = "x"

    sub = SubQuery(db=None, table_name="items", tag="custom").limit(3)
    assert isinstance(sub, SubQuery)
    assert sub.tag == "custom"
    assert sub._limit == 3


def test_validate_identifier_str_subclass_bypasses_cache() -> None:
    from karu.db.dialect import validate_identifier

    assert validate_identifier("users") == "users"

    class UnhashableStr(str):
        __hash__ = None  # type: ignore[assignment]

    assert validate_identifier(UnhashableStr("users")) == "users"
    with pytest.raises(InvalidIdentifierError):
        validate_identifier(UnhashableStr("users; DROP TABLE users"))


async def test_postgres_reset_rolls_back_only_when_in_transaction() -> None:
    import os
    from types import SimpleNamespace

    from karu.db.engine import _configure_idle_pre_ping

    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        _configure_idle_pre_ping(db.primary_engine)
        rollbacks = 0

        class _StubConn:
            def __init__(self, status: int) -> None:
                self.driver_connection = SimpleNamespace(
                    info=SimpleNamespace(transaction_status=status)
                )

            def rollback(self) -> None:
                nonlocal rollbacks
                rollbacks += 1

        pool: Any = db.primary_engine.sync_engine.pool
        record = SimpleNamespace(info={})
        safe = SimpleNamespace(asyncio_safe=True, terminate_only=False)
        unsafe = SimpleNamespace(asyncio_safe=False, terminate_only=False)
        terminating = SimpleNamespace(asyncio_safe=True, terminate_only=True)

        # IDLE connection -> no rollback
        pool.dispatch.reset(_StubConn(0), record, safe)
        assert rollbacks == 0
        # INTRANS connection, but terminate_only or not asyncio_safe -> no rollback
        pool.dispatch.reset(_StubConn(2), record, unsafe)
        pool.dispatch.reset(_StubConn(2), record, terminating)
        assert rollbacks == 0
        # INTRANS connection, asyncio_safe and not terminating -> rolls back
        pool.dispatch.reset(_StubConn(2), record, safe)
        assert rollbacks == 1
    finally:
        await db.close()

    pg_url = os.environ.get("KARU_TEST_POSTGRES_URL")
    if not pg_url:
        return

    from karu.testing import postgres_schema

    async with postgres_schema() as schema_url:
        pg_db = open_db(DatabaseConfig(url=SecretStr(schema_url), pool_size=1, max_overflow=0))
        try:
            # Leave an explicit transaction open on an AUTOCOMMIT connection and close it:
            # reset must roll back before finalize_callback resets autocommit, without leaking.
            conn = await pg_db.primary_engine.connect()
            try:
                ac = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await ac.exec_driver_sql("BEGIN")
            finally:
                await conn.close()
            assert await pg_db.scalar("SELECT 1") == 1
        finally:
            await pg_db.close()
