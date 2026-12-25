"""Pages of ``select()`` queries, and models from route parameters."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace
from typing import Any, ClassVar
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    aliased,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from karu import orm
from karu._internal.errors import NotFoundError
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.pagination import Cursor, InvalidCursorError
from karu.schema import Blueprint, Schema


class Size(Enum):
    SMALL = "s"
    LARGE = "l"


class Base(orm.Model, DeclarativeBase):
    pass


class Writer(Base):
    __tablename__ = "page_writers"
    __route_key__: ClassVar[str | None] = "name"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    secret: Mapped[str] = mapped_column(info=orm.HIDDEN, default="")
    texts: Mapped[list[Text]] = relationship(init=False, back_populates="writer")


class Text(orm.Uuid7Key, orm.SoftDeletes, Base):
    __tablename__ = "page_texts"

    number: Mapped[int]
    rank: Mapped[int | None] = mapped_column(default=None)
    price: Mapped[Decimal | None] = mapped_column(default=None)
    day: Mapped[date | None] = mapped_column(default=None)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)
    size: Mapped[Size | None] = mapped_column(sa.Enum(Size, native_enum=False), default=None)
    writer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("page_writers.id"), default=None)
    writer: Mapped[Writer | None] = relationship(init=False, back_populates="texts")


class Seat(Base):
    __tablename__ = "page_seats"

    row: Mapped[int] = mapped_column(primary_key=True)
    place: Mapped[int] = mapped_column(primary_key=True)


def _writers(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.string("secret")


def _texts(t: Blueprint) -> None:
    t.uuid().primary()
    t.integer("number")
    t.integer("rank").nullable()
    t.decimal("price", 10, 2).nullable()
    t.date("day").nullable()
    t.timestamp_tz("sent_at").nullable()
    t.string("size", 10).nullable()
    t.big_integer("writer_id").nullable()
    t.soft_deletes_tz()


def _seats(t: Blueprint) -> None:
    t.integer("row")
    t.integer("place")
    t.primary(["row", "place"])


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("page_writers", _writers)
        await Schema(db).create("page_texts", _texts)
        await Schema(db).create("page_seats", _seats)
        async with db.session() as s:
            s.add_all([Writer(id=1, name="Ann"), Writer(id=2, name="Bo")])
            await s.flush()
            for n in range(11):
                empty = n % 4 == 0
                moment = datetime(2026, 1, 1 + n % 3, tzinfo=UTC)
                text = Text(
                    number=n,
                    rank=None if empty else n % 3,
                    price=None if empty else Decimal(n % 3) + Decimal("0.5"),
                    day=None if empty else moment.date(),
                    sent_at=None if empty else moment,
                    size=None if empty else [Size.SMALL, Size.LARGE][n % 2],
                    writer_id=1 + n % 2,
                )
                s.add(text)
            s.add(gone := Text(number=99, writer_id=1))
            await s.flush()
            await s.delete(gone)
            s.add_all([Seat(row=r, place=p) for r in range(3) for p in range(3)])
        yield db
    finally:
        await db.close()


async def test_offset_pages(handle: DB) -> None:
    async with handle.session(read_only=True) as s:
        query = sa.select(Text).order_by(Text.number)
        page = await orm.paginate(s, query, page=2, per_page=4)
        assert [text.number for text in page.items] == [4, 5, 6, 7]
        assert (page.total, page.last_page) == (11, 3)
        everything = query.execution_options(with_trashed=True)
        assert (await orm.paginate(s, everything)).total == 12
        simple = await orm.simple_paginate(s, query, page=3, per_page=4)
        assert [text.number for text in simple.items] == [8, 9, 10]
        assert not simple.has_more
        with pytest.raises(ValueError, match="page"):
            await orm.simple_paginate(s, query, page=2**62)
        with pytest.raises(ValueError, match="per_page"):
            await orm.paginate(s, query, per_page=0)


async def test_pages_with_relations(handle: DB) -> None:
    async with handle.session(read_only=True) as s:
        query = sa.select(Writer).options(selectinload(Writer.texts)).order_by(Writer.id)
        page = await orm.paginate(s, query, per_page=1)
        assert (page.total, len(page.items), len(page.items[0].texts)) == (2, 1, 6)
        follow = await orm.cursor_paginate(s, query, per_page=1)
        assert (len(follow.items[0].texts), follow.has_more) == (6, True)
        names = sa.select(Writer.name).join(Writer.texts)
        assert (await orm.paginate(s, names, per_page=20)).items.count("Ann") == 6
        joined = sa.select(Writer).options(joinedload(Writer.texts))
        with pytest.raises(ValueError, match="Use selectinload"):
            await orm.cursor_paginate(s, joined)


@pytest.mark.parametrize("name", ["number", "rank", "price", "day", "sent_at", "size", "id"])
@pytest.mark.parametrize("direction", ["asc", "desc"])
async def test_cursor_pages_visit_each_row_once(handle: DB, name: str, direction: str) -> None:
    async with handle.session(read_only=True) as s:
        column = getattr(Text, name)
        in_order = [getattr(c, direction)() for c in (column, Text.id)]
        expected = list(await s.scalars(sa.select(Text).order_by(*in_order)))
        seen, cursor, before = [], None, None
        while True:
            page = await orm.cursor_paginate(
                s, sa.select(Text), order_by=column, direction=direction, cursor=cursor, per_page=3
            )
            if before is not None:
                back = await orm.cursor_paginate(
                    s,
                    sa.select(Text),
                    order_by=column,
                    direction=direction,
                    cursor=page.prev_cursor,
                    per_page=3,
                )
                assert back.items == before
            before = page.items
            seen += page.items
            if not page.has_more:
                break
            cursor = page.next_cursor
        assert seen == expected


async def test_cursor_pages_sorted_by_a_related_model(handle: DB) -> None:
    async with handle.session(read_only=True) as s:
        query, seen, cursor = sa.select(Text).join(Text.writer), [], None
        for _ in range(6):
            page = await orm.cursor_paginate(
                s, query, order_by=Writer.id, cursor=cursor, per_page=2
            )
            seen += page.items
            cursor = page.next_cursor
        assert len(seen) == len(set(seen)) == 11


async def test_cursor_pages_of_dates_that_sqlite_wrote(handle: DB) -> None:
    await handle.exec("UPDATE page_texts SET sent_at = CURRENT_TIMESTAMP")
    async with handle.session(read_only=True) as s:
        seen, cursor = [], None
        for _ in range(4):
            page = await orm.cursor_paginate(
                s, sa.select(Text), order_by=Text.sent_at, cursor=cursor, per_page=3
            )
            seen += page.items
            cursor = page.next_cursor
        assert len(set(seen)) == 11


async def test_cursor_pages_of_aliases_and_composite_keys(handle: DB) -> None:
    async with handle.session(read_only=True) as s:
        text = aliased(Text)
        query, by = sa.select(text).where(text.number < 9), text.number
        first = await orm.cursor_paginate(s, query, order_by=by, per_page=8)
        rest = await orm.cursor_paginate(s, query, order_by=by, cursor=first.next_cursor)
        assert [t.number for t in first.items + rest.items] == list(range(9))
        seats, cursor = [], None
        for _ in range(5):
            page = await orm.cursor_paginate(s, sa.select(Seat), cursor=cursor, per_page=2)
            seats += [(seat.row, seat.place) for seat in page.items]
            cursor = page.next_cursor
        assert seats == [(r, p) for r in range(3) for p in range(3)]


@pytest.mark.parametrize(
    "values",
    [
        ("x", "y"),
        (1,),
        (1, 2),
        (True, uuid4()),
        (datetime(2026, 1, 1), uuid4()),
        (timedelta(1), uuid4()),
    ],
)
@pytest.mark.parametrize("name", ["rank", "sent_at", "price"])
async def test_made_up_cursors_are_bad_requests(handle: DB, name: str, values: Any) -> None:
    cursor = Cursor(values=values).encode()
    async with handle.session(read_only=True) as s:
        query, column = sa.select(Text), getattr(Text, name)
        if handle.dialect.name == "sqlite" and values in {
            ("x", "y"),
            (1, 2),
        }:  # it compares anything
            await orm.cursor_paginate(s, query, order_by=column, cursor=cursor)
        else:
            with pytest.raises(InvalidCursorError):
                await orm.cursor_paginate(s, query, order_by=column, cursor=cursor)


async def test_hidden_columns_cannot_be_in_a_cursor(handle: DB) -> None:
    async with handle.session(read_only=True) as s:
        with pytest.raises(ValueError, match="hidden column"):
            await orm.cursor_paginate(s, sa.select(Writer), order_by=Writer.secret)


async def test_models_from_routes(handle: DB) -> None:
    def request(**values: str) -> Any:
        return SimpleNamespace(path_value=values.get)

    async with handle.session() as s:
        text = (await s.scalars(sa.select(Text).limit(1))).one()
        assert await orm.from_route(s, Text, request(text=str(text.id))) is text
        query = sa.select(Writer).options(selectinload(Writer.texts))
        assert len((await orm.from_route(s, query, request(name="Ann"), "name")).texts) == 6
        query = sa.select(Writer).options(joinedload(Writer.texts))
        assert (await orm.from_route(s, query, request(name="Bo"), "name")).name == "Bo"
        for wrong in ("nonsense", str(uuid4()), ""):
            with pytest.raises(NotFoundError, match="Text not found"):
                await orm.from_route(s, Text, request(text=wrong))
        with pytest.raises(NotFoundError):
            await orm.from_route(s, Text, request())
        with pytest.raises(NotFoundError):
            others = sa.select(Text).where(Text.number > 90)
            await orm.from_route(s, others, request(text=str(text.id)))
        await s.delete(text)
        await s.flush()
        with pytest.raises(NotFoundError):
            await orm.from_route(s, Text, request(text=str(text.id)))
