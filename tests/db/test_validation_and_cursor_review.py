"""Database rules and cursor pagination, on SQLite and on PostgreSQL when it is configured."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import date, time, timedelta
from typing import Annotated, Any
from uuid import UUID

import pytest
from pydantic import BaseModel, StringConstraints

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.pagination import (
    Cursor,
    InvalidCursorError,
    cursor_paginate_query,
    paginate_query,
    simple_paginate_query,
)
from karu.validation import Exists, Unique, ValidationError, field, validate

UID = UUID("12345678-1234-5678-1234-567812345678")


@pytest.fixture(params=["sqlite", "postgres"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    conn = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        yield conn
    finally:
        await conn.close()


class _User(BaseModel):
    email: Annotated[str, StringConstraints(to_lower=True)]


class _Refs(BaseModel):
    uid: UUID
    born: date


class _Line(BaseModel):
    id: int


class _Lines(BaseModel):
    lines: list[_Line]


async def _people(db: DB) -> None:
    await db.exec("CREATE TABLE people (id BIGINT, email TEXT, uid UUID, born DATE)")
    await db.table("people").insert(
        {"id": 5, "email": "foo@x.test", "uid": str(UID), "born": date(2020, 1, 2)}
    )


async def test_rules_compare_the_value_that_will_be_stored(db: DB) -> None:
    await _people(db)
    with pytest.raises(ValidationError):
        await validate(_User, {"email": "FOO@x.test"}, field("email", Unique("people")), db=db)
    # A route parameter is a string, whatever type the column has.
    rule = field("email", Unique("people", ignore="5"))
    assert (await validate(_User, {"email": "FOO@x.test"}, rule, db=db)).email == "foo@x.test"
    with pytest.raises(ValidationError):
        rule = field("email", Unique("people", ignore="6"))
        await validate(_User, {"email": "foo@x.test"}, rule, db=db)


async def test_rules_bind_uuid_and_date_fields(db: DB) -> None:
    await _people(db)
    data = {"uid": str(UID), "born": "2020-01-02"}
    await validate(_Refs, data, field("born", Exists("people")), db=db)
    with pytest.raises(ValidationError):
        await validate(_Refs, data, field("born", Unique("people")), db=db)
    if db.dialect.name == "postgresql":
        await validate(_Refs, data, field("uid", Exists("people")), db=db)


async def test_wildcard_rules_ask_the_database_once(db: DB) -> None:
    await _people(db)
    calls: list[str] = []
    db.on_query(lambda event: calls.append(event.sql))
    data = {"lines": [{"id": "5"}] * 300 + [{"id": 7}]}
    with pytest.raises(ValidationError) as caught:
        await validate(_Lines, data, field("lines.*.id", Exists("people")), db=db)
    assert list(caught.value.errors) == ["lines.300.id"]
    assert len(calls) == 1
    with pytest.raises(ValidationError) as caught:
        await validate(_Lines, data, field("lines.*.id", Unique("people")), db=db)
    assert len(caught.value.errors) == 300


async def _walk(db: DB, column: str, direction: str) -> tuple[list[Any], list[Any]]:
    """Follow every page forwards, then back to the start."""

    async def page(cursor: str | None) -> Any:
        return await cursor_paginate_query(
            db.table("rows_t"),
            order_column=column,
            direction=direction,
            cursor=cursor,
            per_page=2,
        )

    forward, current = [], await page(None)
    while True:
        forward += [row["id"] for row in current.items]
        if current.next_cursor is None:
            break
        current = await page(current.next_cursor)
    backward = [row["id"] for row in current.items]
    while current.prev_cursor is not None:
        current = await page(current.prev_cursor)
        backward = [row["id"] for row in current.items] + backward
    return forward, backward


@pytest.mark.parametrize("direction", ["asc", "desc"])
async def test_cursor_pages_include_rows_without_a_value(db: DB, direction: str) -> None:
    await db.exec("CREATE TABLE rows_t (id INTEGER, rank INTEGER)")
    for idx, rank in enumerate([1, None, 2, None, 2, 3, None, 1], start=1):
        await db.table("rows_t").insert({"id": idx, "rank": rank})
    forward, backward = await _walk(db, "rank", direction)
    ordered = db.table("rows_t").order_by("rank", direction).order_by("id", direction)
    assert forward == backward == await ordered.pluck("id")


async def test_cursor_orders_by_every_kind_of_column(db: DB) -> None:
    columns: dict[str, list[Any]] = {
        "at_t": [time(1), time(2), time(3)],
        "raw_t": [b"\x01", b"\x02", b"\xff"],
    }
    kinds = {"at_t": "TIME", "raw_t": "BLOB"}
    if db.dialect.name == "postgresql":
        await db.exec("CREATE TYPE mood AS ENUM ('sad', 'ok', 'happy')")
        kinds = {"at_t": "TIME", "raw_t": "BYTEA", "gap_t": "INTERVAL"}
        columns["gap_t"] = [
            timedelta(seconds=1),
            timedelta(days=1),
            timedelta(days=2, microseconds=3),
        ]
        await db.exec("CREATE TABLE moods (id INTEGER, mood mood)")
        for idx, mood in enumerate(["sad", "ok", "happy"], start=1):
            await db.exec(
                "INSERT INTO moods VALUES (:id, CAST(:mood AS mood))", {"id": idx, "mood": mood}
            )
        first = await cursor_paginate_query(db.table("moods"), order_column="mood", per_page=1)
        after = await cursor_paginate_query(
            db.table("moods"), order_column="mood", per_page=5, cursor=first.next_cursor
        )
        assert [row["mood"] for row in after.items] == ["ok", "happy"]
    for column, values in columns.items():
        await db.exec("DROP TABLE IF EXISTS rows_t")
        await db.exec(f"CREATE TABLE rows_t (id INTEGER, {column} {kinds[column]})")
        for idx, value in enumerate(values, start=1):
            await db.table("rows_t").insert({"id": idx, column: value})
        assert await _walk(db, column, "asc") == ([1, 2, 3], [1, 2, 3])


async def test_cursor_works_on_a_join(db: DB) -> None:
    await db.exec("CREATE TABLE owners (id INTEGER, name TEXT)")
    await db.exec("CREATE TABLE notes_t (id INTEGER, owner_id INTEGER, title TEXT)")
    await db.table("owners").insert({"id": 9, "name": "x"})
    for idx in range(1, 4):
        await db.table("notes_t").insert({"id": idx, "owner_id": 9, "title": "same"})
    query = db.table("notes_t").select("notes_t.*").join("owners", "owner_id", "=", "id")
    first = await cursor_paginate_query(query, order_column="title", per_page=2)
    second = await cursor_paginate_query(
        query, order_column="title", per_page=2, cursor=first.next_cursor
    )
    assert [row["id"] for row in second.items] == [3]


async def test_bad_cursors_are_client_errors(db: DB) -> None:
    await db.exec("CREATE TABLE rows_t (id INTEGER, rank INTEGER)")
    bad = [
        "garbage",
        "!!!",
        "eyJ2IjpbWzFdXSwibiI6dHJ1ZX0",  # {"v":[[1]],"n":true}
        "eyJ2IjpbMTAwMDAwMDAwMDAwMDAwMDAwMDAwMDBdLCJuIjp0cnVlfQ",  # an integer over 64 bits
        Cursor(values=(1, 2)).encode(),  # made for a list with a tie-breaker
    ]
    for cursor in bad:
        with pytest.raises(InvalidCursorError) as caught:
            await cursor_paginate_query(db.table("rows_t"), cursor=cursor)
        assert caught.value.status_code == 400


async def test_huge_page_numbers_give_an_empty_page(db: DB) -> None:
    await db.exec("CREATE TABLE rows_t (id INTEGER)")
    await db.table("rows_t").insert({"id": 1})
    page = await paginate_query(db.table("rows_t"), page=10**20)
    assert (page.items, page.total, page.next_page) == ([], 1, None)
    simple = await simple_paginate_query(db.table("rows_t"), page=10**20)
    assert (simple.items, simple.has_more_pages) == ([], False)
