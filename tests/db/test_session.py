"""SQLAlchemy sessions on Karu's connections, on SQLite and PostgreSQL."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, db
from karu._internal.json import SecretStr
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import (
    DB,
    BaseTransactionObserver,
    DBError,
    MultipleRowsError,
    NotFoundError,
    QueryEvent,
    TransactionConcurrencyError,
    UniqueViolationError,
    open_db,
)
from karu.orm import UtcDateTime
from karu.schema import Schema
from karu.testing import RefreshDatabase
from karu.tracing import RecordingTracer


class Base(DeclarativeBase):
    pass


class Note(Base):
    __tablename__ = "session_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(sa.String(50), unique=True)
    seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)


async def _create_table(handle: DB) -> None:
    await Schema(handle).create(
        "session_notes",
        lambda t: (t.id(), t.string("label", 50).unique(), t.timestamp_tz("seen_at").nullable()),
    )


@pytest.fixture
async def notes(db_url: str) -> AsyncIterator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await _create_table(handle)
        yield handle
    finally:
        await handle.close()


async def _labels(handle: DB) -> list[str]:
    return await handle.table("session_notes").order_by("label").pluck("label")


async def test_app_level_helper(notes: DB) -> None:
    app = App(Options(env=read_testing_env(), db=notes))
    async with app.scope():
        async with db.session() as s:
            s.add(Note(label="a"))
        assert await _labels(notes) == ["a"]


async def test_flush_error_is_a_db_error_where_it_is_caught(notes: DB) -> None:
    async with notes.session() as s:
        s.add(Note(label="a"))
    with pytest.raises(DBError):  # the caught error undid the transaction, so it can't commit
        async with notes.session() as s:
            s.add(Note(label="b"))
            await s.flush()
            s.add(Note(label="a"))
            with pytest.raises(UniqueViolationError):
                await s.flush()
    assert await _labels(notes) == ["a"]


async def test_begin_nested_keeps_the_rest(notes: DB) -> None:
    async with notes.session() as s:
        s.add_all([Note(label="a"), Note(label="b")])
        await s.flush()
        with pytest.raises(UniqueViolationError):
            async with s.begin_nested():
                s.add(Note(label="a"))
        s.add(Note(label="c"))
    assert await _labels(notes) == ["a", "b", "c"]


async def test_missing_and_extra_rows(notes: DB) -> None:
    async with notes.session() as s:
        s.add_all([Note(label="a"), Note(label="b")])
    with pytest.raises(NotFoundError):
        async with notes.session() as s:
            await s.get_one(Note, 99)
    with pytest.raises(MultipleRowsError):
        async with notes.session() as s:
            (await s.scalars(sa.select(Note))).one()


@pytest.mark.parametrize("traced", [True, False])
async def test_listeners_and_spans_see_each_statement_once(notes: DB, traced: bool) -> None:
    events: list[QueryEvent] = []
    notes.on_query(events.append)
    tracer = RecordingTracer()
    app = App(Options(env=read_testing_env(), db=notes, tracer=tracer if traced else None))
    async with app.scope(), notes.session() as s:
        s.add(Note(label="a"))
        await s.flush()
        await notes.table("session_notes").count()
        await s.scalars(sa.select(Note))
        async with s.begin_nested():
            await s.execute(sa.text("UPDATE session_notes SET label = 'b'"))
        with pytest.raises(DBError):
            async with s.begin_nested():
                await s.execute(sa.text("SELECT nope FROM session_notes"))
    assert [e.sql.split()[0] for e in events] == ["INSERT", "SELECT", "SELECT", "UPDATE", "SELECT"]
    assert [e.is_write for e in events] == [True, False, False, True, False]
    assert [e.error is None for e in events] == [True, True, True, True, False]
    assert [span.name for span in tracer.spans] == (["db.query"] * 5 if traced else [])


async def test_many_rows_in_one_flush(notes: DB) -> None:
    async with notes.session() as s:
        s.add_all([Note(label=f"{n:04}") for n in range(1500)])
        await s.flush()
        await s.execute(
            sa.update(Note), [{"id": 1, "label": "first"}, {"id": 2, "label": "second"}]
        )
    assert len(await _labels(notes)) == 1500


async def test_two_tasks_cannot_share_a_transaction(notes: DB) -> None:
    async with notes.transaction() as tx, notes.session() as s:
        with tx.acquire_guard():
            task = asyncio.create_task(s.scalars(sa.select(Note)))
            with pytest.raises(TransactionConcurrencyError):
                await task


@pytest.mark.parametrize("change", ["add", "edit", "statement", "text", "with", "bulk", "core"])
@pytest.mark.parametrize("joined", [False, True])
async def test_read_only_session_refuses_changes(notes: DB, change: str, joined: bool) -> None:
    async with notes.session() as s:
        s.add(Note(label="a"))
    outer = notes.transaction() if joined else contextlib.nullcontext()
    with pytest.raises(DBError, match=r"(?i)read-?only"):
        async with outer, notes.session(read_only=True) as s:
            if change == "add":
                s.add(Note(label="b"))
            elif change == "edit":
                (await s.get_one(Note, 1)).label = "b"
            elif change == "statement":
                await s.execute(sa.delete(Note))
            elif change == "text":
                await s.execute(sa.text("DELETE FROM session_notes"))
            elif change == "with":
                await s.execute(sa.text("WITH q AS (SELECT 1) DELETE FROM session_notes"))
            elif change == "bulk":
                await s.run_sync(lambda sync: sync.bulk_save_objects([Note(label="b")]))
            else:
                await (await s.connection()).execute(sa.delete(Note))
    assert await _labels(notes) == ["a"]


async def test_read_only_session_sees_the_open_transaction(notes: DB) -> None:
    async with notes.transaction():
        await notes.table("session_notes").insert({"label": "a"})
        async with notes.session(read_only=True) as s:
            assert (await s.scalars(sa.select(Note.label))).all() == ["a"]


async def test_read_only_session_does_not_wait_for_a_writer(notes: DB) -> None:
    ready, done = asyncio.Event(), asyncio.Event()

    async def write() -> None:
        async with notes.session() as s:
            s.add(Note(label="a"))
            await s.flush()
            ready.set()
            await done.wait()

    writer = asyncio.create_task(write())
    await ready.wait()
    async with asyncio.timeout(3), notes.session(read_only=True) as s:
        assert (await s.scalars(sa.select(Note.label))).all() == []
    done.set()
    await writer


async def test_read_only_session_in_memory_can_use_the_query_builder() -> None:
    handle = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    try:
        await _create_table(handle)
        async with asyncio.timeout(3), handle.session(read_only=True) as s:
            assert await _labels(handle) == []
            assert (await s.scalars(sa.select(Note))).all() == []
    finally:
        await handle.close()


async def test_refresh_database_undoes_sessions(notes: DB) -> None:
    ran: list[str] = []
    async with RefreshDatabase(notes):
        async with notes.session() as s:
            s.add(Note(label="a"))
            tx = notes.active_tx()
            assert tx is not None
            tx.after_commit(lambda: ran.append("after commit"))
            assert ran == []
        assert ran == ["after commit"]
        with pytest.raises(UniqueViolationError):
            async with notes.session() as s:
                s.add(Note(label="a"))
        assert await _labels(notes) == ["a"]
    assert await _labels(notes) == []


async def test_dates_are_stored_like_the_query_builder_stores_them(notes: DB) -> None:
    moment = datetime(2026, 3, 1, 9, 30, 0, 5, tzinfo=timezone(timedelta(hours=2)))
    async with notes.session() as s:
        note = Note(label="orm", seen_at=moment)
        s.add_all([note, Note(label="empty")])
    await notes.table("session_notes").insert({"label": "builder", "seen_at": moment})
    cast = await notes.select("SELECT label, CAST(seen_at AS TEXT) AS t FROM session_notes")
    stored = {row["label"]: row["t"] for row in cast}
    assert stored["orm"] == stored["builder"]
    async with notes.session(read_only=True) as s:
        found = (await s.scalars(sa.select(Note).where(Note.seen_at == moment))).all()
        assert {n.label for n in found} == {"orm", "builder"}
        assert {(n.seen_at, n.seen_at and n.seen_at.tzinfo) for n in found} == {(moment, UTC)}
        assert (await s.scalars(sa.select(Note.seen_at).where(Note.label == "empty"))).one() is None


async def test_dates_need_a_time_zone(notes: DB) -> None:
    with pytest.raises(DBError, match="no time zone"):
        async with notes.session() as s:
            s.add(Note(label="a", seen_at=datetime(2026, 1, 1)))


async def test_database_default_reads_as_utc(notes: DB) -> None:
    await notes.exec("INSERT INTO session_notes (label, seen_at) VALUES ('now', CURRENT_TIMESTAMP)")
    async with notes.session(read_only=True) as s:
        seen = (await s.scalars(sa.select(Note.seen_at))).one()
    assert seen is not None and seen.tzinfo is UTC
    assert abs(datetime.now(UTC) - seen) < timedelta(minutes=1)


async def test_type_declares_the_same_column_as_the_schema_builder(tmp_path: Path) -> None:
    handle = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'x.db'}")))
    try:
        async with handle.transaction() as tx:
            await tx.conn.run_sync(Base.metadata.create_all)
        columns = await handle.select("PRAGMA table_info(session_notes)")
        assert {c["name"]: c["type"] for c in columns}["seen_at"] == "DATETIME"
    finally:
        await handle.close()


async def test_read_only_session_allows_every_kind_of_read(notes: DB) -> None:
    async with notes.session() as s:
        s.add(Note(label="a"))
    async with notes.session(read_only=True) as s:
        query = sa.select(Note).from_statement(sa.text("SELECT * FROM session_notes"))
        assert [n.label for n in await s.scalars(query)] == ["a"]
        assert await s.scalar(sa.func.lower("A")) == "a"
        assert await s.scalar(sa.text("WITH q AS (SELECT 1 AS n) SELECT n FROM q")) == 1
        quoted = "WITH q AS (SELECT 'delete from x' AS n) SELECT n FROM q -- insert into x"
        assert await s.scalar(sa.text(quoted)) == "delete from x"
        cte = sa.select(Note.label).cte()
        assert (await s.scalars(sa.select(cte))).all() == ["a"]
        both = sa.union_all(sa.select(Note.label).limit(1), sa.select(Note.label))
        if notes.dialect.name == "postgresql":  # which puts the first query in parentheses
            assert (await s.scalars(both)).all() == ["a", "a"]


async def test_write_in_a_with_clause_counts_as_a_write(notes: DB) -> None:
    events: list[QueryEvent] = []
    notes.on_query(events.append)
    async with notes.session() as s:
        s.add(Note(label="a"))
        await s.flush()
        await s.execute(sa.text("WITH q AS (SELECT 1) UPDATE session_notes SET label = 'b'"))
    assert [e.is_write for e in events] == [True, True]


async def test_session_first_used_inside_a_savepoint(notes: DB) -> None:
    async with notes.session() as s:
        async with notes.transaction():
            s.add(Note(label="a"))
            await s.flush()
        s.add(Note(label="b"))
    assert await _labels(notes) == ["a", "b"]


async def test_failed_begin_nested_undoes_the_query_builder_and_callbacks(notes: DB) -> None:
    ran: list[str] = []
    async with notes.session() as s:
        tx = notes.active_tx()
        assert tx is not None
        with pytest.raises(RuntimeError):
            async with s.begin_nested():
                await notes.table("session_notes").insert({"label": "lost"})
                tx.after_commit(lambda: ran.append("lost"))
                raise RuntimeError
        with pytest.raises(UniqueViolationError):
            async with s.begin_nested():
                tx.after_commit(lambda: ran.append("lost too"))
                s.add_all([Note(label="x"), Note(label="x")])
        async with s.begin_nested():
            await notes.table("session_notes").insert({"label": "kept"})
            tx.after_commit(lambda: ran.append("kept"))
        assert ran == []
    assert ran == ["kept"]
    assert await _labels(notes) == ["kept"]


async def test_observers_see_begin_nested(notes: DB) -> None:
    seen: list[str] = []

    class Observer(BaseTransactionObserver):
        async def on_savepoint(self) -> None:  # ty: ignore[incompatible-method-override]
            seen.append("savepoint")

        def on_release(self) -> None:
            seen.append("release")

        def on_rollback(self) -> None:
            seen.append("rollback")

    notes.observe(Observer())
    async with notes.session() as s:
        async with s.begin_nested():
            pass
        undone = await s.begin_nested()
        await undone.rollback()
    assert seen == ["savepoint", "release", "savepoint", "rollback"]


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("failed", [False, True])
async def test_rollback_undoes_the_block_without_an_error(
    notes: DB, nested: bool, failed: bool
) -> None:
    ran: list[str] = []
    outer = notes.transaction() if nested else contextlib.nullcontext()
    async with outer, notes.session() as s:
        await notes.table("session_notes").insert({"label": "a"})
        tx = notes.active_tx()
        assert tx is not None
        tx.after_commit(lambda: ran.append("ran"))
        if failed:
            s.add(Note(label="a"))
            with pytest.raises(UniqueViolationError):
                await s.flush()
        await s.rollback()
    assert ran == []
    assert await _labels(notes) == []


async def test_connection_raises_sqlalchemy_errors_again_after_the_session(notes: DB) -> None:
    async with notes.transaction() as tx:
        async with notes.session() as s:
            await s.scalars(sa.select(Note))
        with pytest.raises(DBAPIError):
            async with tx.conn.begin_nested():
                await tx.conn.execute(sa.text("SELECT nope FROM session_notes"))


async def test_date_arithmetic(notes: DB) -> None:
    moment = datetime(2026, 3, 1, tzinfo=UTC)
    query = sa.select(Note.label).where(Note.seen_at - timedelta(hours=1) < moment)
    async with notes.session() as s:
        s.add(Note(label="a", seen_at=moment))
    if notes.dialect.name == "sqlite":
        with pytest.raises(DBError, match="timedelta"):
            async with notes.session() as s:
                await s.scalars(query)
        return
    async with notes.session() as s:
        assert (await s.scalars(query)).all() == ["a"]


async def test_read_only_ends_with_its_block(notes: DB) -> None:
    async with notes.session() as s:
        s.add(Note(label="a"))
        await s.flush()
        async with notes.session(read_only=True) as r:
            assert (await r.scalars(sa.select(Note.label))).all() == ["a"]
            async with notes.session(read_only=True) as inner:
                assert (await inner.scalars(sa.select(Note.label))).all() == ["a"]
            with pytest.raises(DBError, match=r"(?i)read-?only"):
                async with r.begin_nested():
                    await r.execute(sa.delete(Note))
        s.add(Note(label="b"))
        await s.flush()
        with pytest.raises(DBError, match=r"(?i)read-?only"):
            async with notes.session(read_only=True) as r:
                await r.execute(sa.delete(Note))
        s.add(Note(label="c"))
    assert await _labels(notes) == ["a", "b", "c"]


async def test_read_only_session_in_memory_refuses_raw_sql() -> None:
    handle = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    try:
        await _create_table(handle)
        with pytest.raises(DBError, match="readonly"):
            async with handle.session(read_only=True) as s:
                await s.execute(sa.text("DELETE FROM session_notes"))
        async with handle.session() as s:
            s.add(Note(label="a"))
        assert await _labels(handle) == ["a"]
    finally:
        await handle.close()


async def test_failed_read_only_session_keeps_its_connection(tmp_path: Path) -> None:
    handle = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'x.db'}"), pool_size=1))
    opened: list[object] = []
    event.listen(handle.primary_engine.sync_engine, "connect", lambda c, _: opened.append(c))
    try:
        await _create_table(handle)
        with pytest.raises(DBError):
            async with handle.session(read_only=True) as s:
                await s.execute(sa.text("DELETE FROM session_notes"))
        await handle.table("session_notes").insert({"label": "a"})
        assert len(opened) == 1
    finally:
        await handle.close()


async def test_read_only_session_allows_setting_the_same_value(notes: DB) -> None:
    async with notes.session() as s:
        s.add(Note(label="a"))
    async with notes.session(read_only=True) as s:
        note = await s.get_one(Note, 1)
        note.label = note.label.strip()


@pytest.mark.parametrize("cancelled", [False, True])
async def test_connection_can_write_again_after_a_read_only_session(
    db_url: str, cancelled: bool
) -> None:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url), pool_size=1, max_overflow=0))
    try:
        await _create_table(handle)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(0.1 if cancelled else 5):
                async with handle.session(read_only=True) as s:
                    await s.scalars(sa.select(Note))
                    if cancelled:
                        await asyncio.sleep(5)
        for label in ("a", "b", "c"):
            async with handle.session() as s:
                s.add(Note(label=label))
        assert await _labels(handle) == ["a", "b", "c"]
    finally:
        await handle.close()


async def test_undone_begin_nested_refuses_more_work(notes: DB) -> None:
    ran: list[str] = []
    async with notes.session() as s:
        s.add(Note(label="a"))
        tx = notes.active_tx()
        assert tx is not None
        with pytest.raises(DBError, match="Leave the block"):
            async with s.begin_nested():
                tx.after_commit(lambda: ran.append("lost"))
                s.add(Note(label="a"))
                with pytest.raises(UniqueViolationError):
                    await s.flush()
                await notes.table("session_notes").insert({"label": "lost"})
        await notes.table("session_notes").insert({"label": "b"})
        tx.after_commit(lambda: ran.append("kept"))
    assert ran == ["kept"]
    assert await _labels(notes) == ["a", "b"]


async def test_undone_begin_nested_around_a_transaction_saves_nothing(notes: DB) -> None:
    ran: list[str] = []
    with pytest.raises(DBError):
        async with notes.session() as s:
            s.add(Note(label="a"))
            tx = notes.active_tx()
            assert tx is not None
            with pytest.raises(DBError):
                async with s.begin_nested():
                    tx.after_commit(lambda: ran.append("lost"))
                    async with notes.transaction():
                        s.add(Note(label="a"))
                        with pytest.raises(UniqueViolationError):
                            await s.flush()
            await notes.table("session_notes").insert({"label": "b"})
    assert ran == []
    assert await _labels(notes) == []


async def test_another_savepoint_does_not_revive_an_undone_one(notes: DB) -> None:
    with pytest.raises(DBError):
        async with notes.session() as s:
            s.add(Note(label="a"))
            await s.flush()
            async with s.begin_nested():
                s.add(Note(label="a"))
                with pytest.raises(UniqueViolationError):
                    await s.flush()
                with pytest.raises(DBError):
                    async with notes.session() as other, other.begin_nested():
                        await other.scalars(sa.select(Note))
                await notes.table("session_notes").insert({"label": "lost"})
    assert await _labels(notes) == []


async def test_cancelled_read_only_session_leaves_a_connection_that_can_write(
    tmp_path: Path,
) -> None:
    url = f"sqlite:///{tmp_path / 'x.db'}"
    handle = open_db(DatabaseConfig(url=SecretStr(url), pool_size=1, max_overflow=0))

    async def read(ready: asyncio.Event) -> None:
        async with handle.session(read_only=True):
            ready.set()

    try:
        await _create_table(handle)
        for turns in range(40):  # cancel at different steps of closing the session
            ready = asyncio.Event()
            task = asyncio.create_task(read(ready))
            await ready.wait()
            for _ in range(turns):
                await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await handle.table("session_notes").insert({"label": str(turns)})
        assert len(await _labels(handle)) == 40
    finally:
        await handle.close()


@pytest.mark.parametrize("fails", [False, True])
async def test_cancelled_session_keeps_the_outer_transaction_whole(
    db_url: str, fails: bool
) -> None:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url), pool_size=1, max_overflow=0))

    async def write(turns: int, ready: asyncio.Event) -> None:
        async with handle.transaction():
            await handle.table("session_notes").insert({"label": f"before {turns}"})
            with contextlib.suppress(asyncio.CancelledError, ValueError):
                async with handle.session() as s:
                    s.add(Note(label=f"inner {turns}"))
                    await s.flush()
                    ready.set()
                    if fails:
                        raise ValueError
            await handle.table("session_notes").insert({"label": f"after {turns}"})

    try:
        await _create_table(handle)
        for turns in range(40):  # cancel at different steps of ending the session
            ready = asyncio.Event()
            task = asyncio.create_task(write(turns, ready))
            await ready.wait()
            for _ in range(turns):
                await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            labels = await _labels(handle)  # needs the pool's only connection
            assert (f"before {turns}" in labels) == (f"after {turns}" in labels)
            if fails or f"before {turns}" not in labels:
                assert f"inner {turns}" not in labels
    finally:
        await handle.close()


async def test_postgres_top_level_read_only_session_avoids_set_transaction(notes: DB) -> None:
    if notes.dialect.name != "postgresql":
        pytest.skip("PostgreSQL-only check")

    from sqlalchemy import event

    seen: list[str] = []

    def _record(
        _conn: object, _cur: object, stmt: str, _params: object, _ctx: object, _many: bool
    ) -> None:
        seen.append(stmt.strip())

    event.listen(notes.primary_engine.sync_engine, "before_cursor_execute", _record)
    try:
        async with notes.session(read_only=True) as s:
            assert (await s.scalars(sa.select(Note.label))).all() == []
        assert not any("SET TRANSACTION READ ONLY" in s.upper() for s in seen)

        with pytest.raises(DBError, match=r"(?i)read-?only"):
            async with notes.session(read_only=True) as s:
                s.add(Note(label="blocked"))
                await s.flush()

        async with notes.session() as s:
            s.add(Note(label="ok"))
        assert await _labels(notes) == ["ok"]
    finally:
        event.remove(notes.primary_engine.sync_engine, "before_cursor_execute", _record)


async def test_top_level_read_only_session_supports_begin_nested(notes: DB) -> None:
    async with notes.session() as s:
        s.add(Note(label="a"))

    async with notes.session(read_only=True) as s:
        async with s.begin_nested():
            assert (await s.scalars(sa.select(Note.label))).all() == ["a"]
        with pytest.raises(DBError, match=r"(?i)read-?only"):
            async with s.begin_nested():
                await s.execute(sa.delete(Note))
        assert (await s.scalars(sa.select(Note.label))).all() == ["a"]

    # The pooled connection can still write afterwards.
    async with notes.session() as s:
        s.add(Note(label="b"))
    assert await _labels(notes) == ["a", "b"]


async def test_commit_then_refresh_in_session_gives_actionable_flush_hint(notes: DB) -> None:
    expected = (
        r"db\.session\(\) manages and commits its transaction automatically on exit; "
        r"use await session\.flush\(\) instead of await session\.commit\(\)"
    )

    with pytest.raises(DBError, match=expected):
        async with notes.session() as s:
            note = Note(label="committed-early")
            s.add(note)
            await s.commit()
            await s.refresh(note)

    # Also applies when db.session() joins an outer db.transaction() savepoint.
    with pytest.raises(DBError, match=expected):
        async with notes.transaction(), notes.session() as s:
            note = Note(label="nested-committed-early")
            s.add(note)
            await s.commit()
            await s.execute(sa.select(Note))

    # Using await session.flush() as suggested assigns the PK and allows refresh/queries.
    async with notes.session() as s:
        note = Note(label="flushed-properly")
        s.add(note)
        await s.flush()
        await s.refresh(note)
        assert note.id is not None
    assert await _labels(notes) == ["flushed-properly"]
