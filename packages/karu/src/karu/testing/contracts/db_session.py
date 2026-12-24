"""Reusable contracts for SQLAlchemy sessions on Karu's transactions and replicas."""

from __future__ import annotations

from contextlib import suppress

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu._internal.scope import enter_unit
from karu.db import DB, QueryEvent, UniqueViolationError, writer
from karu.schema import Schema
from karu.testing.contracts._helpers import require_capability
from karu.testing.contracts.db_core import _DummyApp

__all__ = ["contract_db_session_replicas", "contract_db_sessions"]


class _Base(DeclarativeBase):
    pass


class _Item(_Base):
    __tablename__ = "contract_session"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(sa.String(64), unique=True)


async def _create_table(db: DB) -> None:
    schema = Schema(db)
    await schema.drop_if_exists("contract_session")
    await schema.create("contract_session", lambda t: (t.id(), t.string("label", 64).unique()))


async def _expect_labels(db: DB, expected: list[str], what: str) -> None:
    labels = await db.table("contract_session").order_by("label").pluck("label")
    require_capability(labels == expected, f"{what}: expected {expected}, found {labels}")


async def contract_db_sessions(db: DB) -> None:
    """Verify commit, rollback, nesting, and one transaction shared with the query builder."""
    await _create_table(db)

    committed: list[str] = []
    async with db.session() as session:
        item = _Item(label="orm")
        session.add(item)
        await session.flush()
        await _expect_labels(db, ["orm"], "the query builder must see flushed rows")
        await db.table("contract_session").insert({"label": "builder"})
        found = (await session.scalars(sa.select(_Item.label).order_by(_Item.label))).all()
        require_capability(found == ["builder", "orm"], f"the session must see both: {found}")
        tx = db.active_tx()
        require_capability(tx is not None, "a session must open a transaction")
        if tx is not None:
            tx.after_commit(lambda: committed.append("ran"))
    require_capability(committed == ["ran"], "after_commit must run once the session commits")
    require_capability(item.label == "orm", "objects must stay usable after the block")
    await _expect_labels(db, ["builder", "orm"], "commit")

    with suppress(RuntimeError):
        async with db.session() as session:
            session.add(_Item(label="lost"))
            await session.flush()
            await db.table("contract_session").insert({"label": "lost too"})
            raise RuntimeError("abort")
    await _expect_labels(db, ["builder", "orm"], "rollback")

    async with db.session() as outer:
        outer.add(_Item(label="outer"))
        await outer.flush()
        refused = False
        try:
            async with db.session() as inner:
                inner.add(_Item(label="inner"))
                await inner.flush()
                inner.add(_Item(label="orm"))
        except UniqueViolationError:
            refused = True
        require_capability(refused, "a duplicate must raise UniqueViolationError")
        async with db.session() as inner:
            inner.add(_Item(label="second"))
        outer.add(_Item(label="tail"))
    await _expect_labels(db, ["builder", "orm", "outer", "second", "tail"], "nested sessions")

    with suppress(RuntimeError):
        async with db.transaction():
            async with db.session() as session:
                session.add(_Item(label="undone"))
            raise RuntimeError("abort outer")
    await _expect_labels(
        db, ["builder", "orm", "outer", "second", "tail"], "a session must not commit on its own"
    )


async def contract_db_session_replicas(db: DB) -> None:
    """Verify that only read-only sessions use a replica, until something is written."""
    require_capability(bool(db.read_engines), "contract_db_session_replicas needs a read replica")
    await _create_table(db)
    events: list[QueryEvent] = []
    db.on_query(events.append)
    app = _DummyApp(db)

    async def reads_from_replica(*, read_only: bool) -> bool:
        async with db.session(read_only=read_only) as session:
            await session.scalars(sa.select(_Item))
        return events[-1].is_replica

    async with enter_unit(app):
        require_capability(await reads_from_replica(read_only=True), "must read from the replica")
        require_capability(
            not await reads_from_replica(read_only=False), "a session must use the primary"
        )
        with writer(db):
            require_capability(
                not await reads_from_replica(read_only=True), "writer() must force the primary"
            )
        require_capability(
            await reads_from_replica(read_only=True), "reading must not pin later reads"
        )
        async with db.session() as session:
            session.add(_Item(label="fresh"))
        require_capability(
            not await reads_from_replica(read_only=True), "a write must pin later reads"
        )
