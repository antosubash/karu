"""Tests for ``record_queries`` and ``assert_query_count``."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import ClassVar

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

from karu import orm
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, UniqueViolationError, open_db
from karu.schema import Schema
from karu.testing import assert_query_count, record_queries


class Base(orm.Model, DeclarativeBase):
    pass


class Shelf(orm.SoftDeletes, Base):
    __tablename__ = "shelves"
    # The guide shows both annotations, and "ty check" must accept them.
    __route_key__: ClassVar[str] = "name"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Book(Base):
    __tablename__ = "books"
    __route_key__: ClassVar[str | None] = None

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    shelf_id: Mapped[int] = mapped_column(sa.ForeignKey("shelves.id"))
    shelf: Mapped[Shelf | None] = relationship(init=False)


@pytest.fixture
async def db() -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    s = Schema(database)
    try:
        await s.create(
            "shelves",
            lambda t: (
                t.id(),
                t.string("name"),
                t.soft_deletes_tz(),
                t.index("name", unique=True, where="deleted_at IS NULL"),
            ),
        )
        await s.create("books", lambda t: (t.id(), t.foreign_id("shelf_id").constrained("shelves")))
        await database.table("shelves").insert_many([{"name": "a"}, {"name": "b"}])
        await database.table("books").insert_many([{"shelf_id": 1}, {"shelf_id": 2}])
        yield database
    finally:
        await database.close()


async def test_queries_are_counted_and_listed(db: DB) -> None:
    async with db.session() as session:
        with assert_query_count(db, 2):
            (await session.scalars(sa.select(Book).options(selectinload(Book.shelf)))).all()

    error = r"Expected 1 queries, but 3 were sent:\n2 x SELECT"
    with pytest.raises(AssertionError, match=error), assert_query_count(db, 1):
        for id_ in await db.table("books").pluck("shelf_id"):
            await db.table("shelves").where("id", id_).first()


async def test_queries_after_the_block_are_not_counted(db: DB) -> None:
    with record_queries(db) as outer:
        with record_queries(db) as inner:
            await db.table("books").count()
        await db.table("books").count()
    await db.table("books").count()
    assert [len(outer), len(inner)] == [2, 1]
    assert "books" in inner[0].sql


async def test_an_error_in_the_block_is_not_hidden(db: DB) -> None:
    with pytest.raises(LookupError), assert_query_count(db, 5):
        raise LookupError


async def test_a_deleted_parent_loads_with_trashed(db: DB) -> None:
    async with db.session() as session:
        await session.delete(await session.get_one(Shelf, 1))
    books = sa.select(Book).options(selectinload(Book.shelf)).order_by(Book.id)
    async with db.session() as session:
        shelves = [book.shelf for book in await session.scalars(books)]
        assert shelves[0] is None
        assert shelves[1] is not None
    async with db.session() as session:
        found = await session.scalars(books.execution_options(with_trashed=True))
        assert [book.shelf.name for book in found if book.shelf] == ["a", "b"]


async def test_a_partial_unique_index_frees_the_name_of_a_deleted_row(db: DB) -> None:
    async with db.session() as session:
        await session.delete(await session.get_one(Shelf, 1))
    await db.table("shelves").insert({"name": "a"})
    with pytest.raises(UniqueViolationError):
        await db.table("shelves").insert({"name": "a"})
