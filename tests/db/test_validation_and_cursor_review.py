"""Database rules and cursor pagination, on SQLite and on PostgreSQL when it is configured."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import AsyncGenerator
from datetime import date, time, timedelta
from decimal import Decimal
from enum import IntEnum
from typing import Annotated, Any
from uuid import UUID

import pytest
from pydantic import BaseModel, BeforeValidator, StringConstraints, model_validator

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.db import raw as raw_sql
from karu.db.errors import DBError
from karu.pagination import (
    Cursor,
    InvalidCursorError,
    InvalidPageError,
    cursor_paginate_query,
    paginate_query,
    simple_paginate_query,
)
from karu.validation import (
    Exists,
    Unique,
    ValidationContext,
    ValidationError,
    field,
    validate,
)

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


class _Names(BaseModel):
    names: list[str]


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
    await validate(_Refs, data, field("uid", Exists("people")), db=db)


async def test_wildcard_rules_ask_the_database_in_batches(db: DB) -> None:
    await _people(db)
    calls: list[str] = []
    db.on_query(lambda event: calls.append(event.sql))
    data = {"lines": [{"id": "5"}] * 300 + [{"id": 7}]}
    with pytest.raises(ValidationError) as caught:
        await validate(_Lines, data, field("lines.*.id", Exists("people")), db=db)
    assert list(caught.value.errors) == ["lines.300.id"]
    assert len(calls) == 2
    with pytest.raises(ValidationError) as caught:
        await validate(_Lines, data, field("lines.*.id", Unique("people")), db=db)
    assert len(caught.value.errors) == 300


async def test_wildcard_rules_agree_with_a_check_per_item(db: DB) -> None:
    collation = "NOCASE"
    if db.dialect.name == "postgresql":
        collation = "nocase"
        await db.exec(
            "CREATE COLLATION nocase "
            "(provider = icu, locale = 'und-u-ks-level2', deterministic = false)"
        )
    await db.exec(f"CREATE TABLE tags_t (name TEXT COLLATE {collation})")
    await db.table("tags_t").insert({"name": "Red"})
    rule = field("names.*", Exists("tags_t", "name"))
    assert (await validate(_Names, {"names": ["red", "Red", "RED"]}, rule, db=db)).names
    calls: list[str] = []
    db.on_query(lambda event: calls.append(event.sql))
    names = ["red", *(f"other{idx}" for idx in range(300)), "RED"]
    with pytest.raises(ValidationError) as caught:
        await validate(_Names, {"names": names}, rule, db=db)
    assert list(caught.value.errors) == [f"names.{idx}" for idx in range(1, 301)]
    assert len(calls) == 2


async def test_typed_fields_match_columns_of_any_type(db: DB) -> None:
    await db.exec("CREATE TABLE refs (uid TEXT, born TEXT, n BIGINT)")
    await db.table("refs").insert({"uid": str(UID), "born": "2020-01-02", "n": 5})
    data = {"uid": str(UID).upper(), "born": "2020-01-02"}
    rules = [field(name, Exists("refs")) for name in ("uid", "born")]
    await validate(_Refs, data, *rules, db=db)
    assert await db.table("refs").where("n", "5").exists()
    assert await db.table("refs").where_in("n", ["5", "6"]).exists()
    assert await db.table("refs").where_in("n", [4, "5"]).exists()


class _Level(IntEnum):
    LOW = 1
    HIGH = 2


async def test_where_in_accepts_integer_enums(db: DB) -> None:
    await db.exec("CREATE TABLE levels (n INTEGER)")
    await db.table("levels").insert({"n": 1})
    assert await db.table("levels").where_in("n", [_Level.LOW, _Level.HIGH]).pluck("n") == [1]
    assert await db.table("levels").exists_each("n", list(_Level)) == [True, False]


async def test_wildcard_rules_accept_mixed_numbers(db: DB) -> None:
    class _Amounts(BaseModel):
        amounts: list[int | Decimal]

    await db.exec("CREATE TABLE sums (amount NUMERIC)")
    await db.table("sums").insert({"amount": 1})
    data = {"amounts": [1, Decimal("2.5"), 10**12]}
    with pytest.raises(ValidationError) as caught:
        await validate(_Amounts, data, field("amounts.*", Exists("sums", "amount")), db=db)
    assert list(caught.value.errors) == ["amounts.1", "amounts.2"]


async def test_durations_are_looked_up_as_sent_on_sqlite(db: DB) -> None:
    class _Slot(BaseModel):
        gap: timedelta

    kind = "INTERVAL" if db.dialect.name == "postgresql" else "TEXT"
    await db.exec(f"CREATE TABLE slots (gap {kind})")
    stored = timedelta(hours=1) if db.dialect.name == "postgresql" else "PT1H"
    await db.table("slots").insert({"gap": stored})
    with pytest.raises(ValidationError):
        await validate(_Slot, {"gap": "PT1H"}, field("gap", Unique("slots")), db=db)


async def test_a_value_that_becomes_none_is_not_looked_up(db: DB) -> None:
    class _Choice(BaseModel):
        cat: Annotated[int | None, BeforeValidator(lambda value: value or None)]

    class _Choices(BaseModel):
        cats: list[_Choice]

    await db.exec("CREATE TABLE cats (id BIGINT)")
    await validate(_Choice, {"cat": ""}, field("cat", Exists("cats", "id")), db=db)
    data = {"cats": [{"cat": ""}, {"cat": ""}]}
    await validate(_Choices, data, field("cats.*.cat", Exists("cats", "id")), db=db)


async def test_unique_ignores_a_uuid_in_any_spelling(db: DB) -> None:
    await db.exec("CREATE TABLE members (id UUID, email TEXT)")
    await db.table("members").insert({"id": str(UID), "email": "a@x.test"})
    for ignore in (str(UID).upper(), UID.hex, UID):
        rule = field("email", Unique("members", ignore=ignore))
        await validate(_User, {"email": "a@x.test"}, rule, db=db)


async def test_wildcard_rules_look_up_dates(db: DB) -> None:
    class _Days(BaseModel):
        days: list[date]

    await _people(db)
    data = {"days": ["2020-01-02", "2020-01-03"]}
    with pytest.raises(ValidationError) as caught:
        await validate(_Days, data, field("days.*", Exists("people", "born")), db=db)
    assert list(caught.value.errors) == ["days.1"]


async def test_exists_each_answers_for_every_value(db: DB) -> None:
    await _people(db)
    assert await db.table("people").exists_each("id", [5, 6, 5]) == [True, False, True]
    assert await db.table("people").where("email", "no").exists_each("id", [5]) == [False]
    assert await db.table("people").exists_each("id", []) == []
    many = await db.table("people").exists_each("id", range(2500))
    assert [idx for idx, found in enumerate(many) if found] == [5]
    ordered = db.table("people").latest("born").limit(1)
    assert await ordered.exists_each("email", ["foo@x.test", "no"]) == [True, False]
    assert await db.table("people").exists_each("id", [None, 9]) == [False, False]
    await db.table("people").insert({"email": "no-id@x.test"})
    assert await db.table("people").exists_each("id", [None, 9]) == [True, False]


async def test_wildcard_rules_use_the_check_of_a_subclass(db: DB) -> None:
    class _KnownTag(Exists):
        async def check(self, value: Any, ctx: ValidationContext) -> str | None:
            return None if value == "new" else await super().check(value, ctx)

    await db.exec("CREATE TABLE tags_t (name TEXT)")
    rule = field("names.*", _KnownTag("tags_t", "name"))
    with pytest.raises(ValidationError) as caught:
        await validate(_Names, {"names": ["new", "old"]}, rule, db=db)
    assert list(caught.value.errors) == ["names.1"]


async def test_unique_ignores_a_row_by_a_qualified_column(db: DB) -> None:
    await _people(db)
    rule = field("email", Unique("people", ignore="5", ignore_column="people.id"))
    await validate(_User, {"email": "foo@x.test"}, rule, db=db)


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


@pytest.mark.parametrize(("column", "direction"), [("id", "desc"), ("rank", "asc")])
async def test_later_pages_seek_in_an_index(column: str, direction: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec("CREATE TABLE rows_t (id INTEGER PRIMARY KEY, rank INTEGER)")
        await db.exec("CREATE INDEX by_rank ON rows_t (rank, id)")
        for idx in range(1, 5):
            await db.table("rows_t").insert({"id": idx, "rank": idx})
        calls: list[str] = []
        db.on_query(lambda event: calls.append(event.sql))
        await _walk(db, column, direction)
        sql = re.sub(r"\?|:\w+", "2", next(call for call in calls if "WHERE" in call))
        plan = await db.select(f"EXPLAIN QUERY PLAN {sql}")
    finally:
        await db.close()
    assert "SEARCH" in plan[0]["detail"]


async def test_cursor_orders_by_a_boolean_column(db: DB) -> None:
    await db.exec("CREATE TABLE rows_t (id INTEGER, done BOOLEAN)")
    raw = Cursor(values=(True, 1)).encode()
    await cursor_paginate_query(db.table("rows_t"), order_column="done", cursor=raw)
    for idx, done in enumerate([True, False, None, True, False], start=1):
        await db.table("rows_t").insert({"id": idx, "done": done})
    ordered = await db.table("rows_t").order_by("done").order_by("id").pluck("id")
    assert await _walk(db, "done", "asc") == (ordered, ordered)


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


def _raw_cursor(*values: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps({"v": values, "n": True}).encode()).decode()


async def test_cursors_that_do_not_fit_the_column_are_client_errors(db: DB) -> None:
    await db.exec("CREATE TABLE rows_t (id BIGINT)")
    bad: list[Any] = [
        {"__t": "td", "v": "-99999999999999999"},
        {"__t": "dec", "v": "1e300000000"},
        {"__t": "dec", "v": "NaN"},
    ]
    if db.dialect.name == "postgresql":  # SQLite compares values of any type
        bad += ["text", "nul\x00", {"__t": "d", "v": "2026-01-02"}, {"__t": "bytes", "v": "00"}]
    for value in bad:
        with pytest.raises(InvalidCursorError):
            await cursor_paginate_query(db.table("rows_t"), cursor=_raw_cursor(value))


@pytest.mark.parametrize("page", [0, -1, 10**20])
async def test_a_page_the_database_cannot_reach_is_a_client_error(db: DB, page: int) -> None:
    await db.exec("CREATE TABLE rows_t (id INTEGER)")
    for paginate in (paginate_query, simple_paginate_query):
        with pytest.raises(InvalidPageError) as error:
            await paginate(db.table("rows_t"), page=page)
        assert error.value.status_code == 400


@pytest.mark.parametrize("values", [[None], [None, None], ["a", None]])
async def test_a_cursor_that_names_no_row_is_refused(db: DB, values: list[object]) -> None:
    await db.exec("CREATE TABLE rows_t (id INTEGER, title TEXT)")
    order = "title" if len(values) == 2 else "id"
    with pytest.raises(InvalidCursorError):
        await cursor_paginate_query(
            db.table("rows_t"), order_column=order, cursor=_raw_cursor(*values)
        )


@pytest.mark.parametrize("columns", [("reads.title", "readers.id"), ("reads.*",)])
async def test_cursor_on_a_join_ignores_the_other_tables_id(
    db: DB, columns: tuple[str, ...]
) -> None:
    await db.exec("CREATE TABLE readers (id INTEGER PRIMARY KEY)")
    await db.exec("CREATE TABLE reads (id INTEGER PRIMARY KEY, title TEXT, reader_id INTEGER)")
    for reader in (101, 102):
        await db.table("readers").insert({"id": reader})
    for n in range(1, 7):
        await db.table("reads").insert({"id": n, "title": f"t{n}", "reader_id": 101 + n % 2})
    query = db.table("reads").select(*columns).join("readers", "reader_id", "=", "id")
    titles: list[str] = []
    cursor = None
    while True:
        page = await cursor_paginate_query(query, order_column="title", cursor=cursor, per_page=2)
        titles += [row["title"] for row in page.items]
        assert not [key for row in page.items for key in row if key.startswith("_cursor")]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert titles == [f"t{n}" for n in range(1, 7)]


async def test_one_page_needs_no_cursor_columns(db: DB) -> None:
    await db.exec("CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT)")
    await db.table("tags").insert({"id": 1, "name": "a"})
    page = await cursor_paginate_query(db.table("tags").select("name"), order_column="name")
    assert page.items == [{"name": "a"}]


async def test_a_derived_value_is_looked_up_when_null_was_sent(db: DB) -> None:
    class _Post(BaseModel):
        title: str
        slug: str | None = None

        @model_validator(mode="after")
        def _derive(self) -> _Post:
            self.slug = self.slug or self.title
            return self

    await db.exec("CREATE TABLE slugs (slug TEXT)")
    await db.table("slugs").insert({"slug": "a"})
    with pytest.raises(ValidationError):
        await validate(_Post, {"title": "a", "slug": None}, field("slug", Unique("slugs")), db=db)


async def test_text_that_cannot_be_an_id_matches_no_row(db: DB) -> None:
    class _Refs(BaseModel):
        one: str
        many: list[str]

    await db.exec("CREATE TABLE targets (id BIGINT)")
    await db.table("targets").insert({"id": 1})
    rules = [field("one", Exists("targets", "id")), field("many.*", Exists("targets", "id"))]
    await validate(_Refs, {"one": "1", "many": ["1", "1"]}, *rules, db=db)
    with pytest.raises(ValidationError) as caught:
        await validate(_Refs, {"one": "x", "many": ["1", "x"]}, *rules, db=db)
    assert list(caught.value.errors) == ["one", "many.1"]
    async with db.transaction():
        with pytest.raises(ValidationError) as caught:
            await validate(_Refs, {"one": "x", "many": ["1", "x"]}, *rules, db=db)
        assert list(caught.value.errors) == ["one", "many.1"]
        assert await db.table("targets").count() == 1


async def test_a_number_too_large_for_the_database_matches_no_row(db: DB) -> None:
    class _Ref(BaseModel):
        id: int

    await db.exec("CREATE TABLE targets (id BIGINT)")
    with pytest.raises(ValidationError):
        await validate(_Ref, {"id": 10**30}, field("id", Exists("targets", "id")), db=db)


async def test_each_key_of_a_mapping_is_looked_up_in_its_own_column(db: DB) -> None:
    class _Card(BaseModel):
        contact: dict[str, str]

    await db.exec("CREATE TABLE cards (name TEXT, email TEXT)")
    await db.table("cards").insert({"name": "x", "email": "e@x"})
    data = {"contact": {"name": "new", "email": "e@x"}}
    with pytest.raises(ValidationError) as caught:
        await validate(_Card, data, field("contact.*", Unique("cards")), db=db)
    assert list(caught.value.errors) == ["contact.email"]


@pytest.mark.parametrize("joined", [False, True])
async def test_cursor_sorts_by_a_computed_column(db: DB, joined: bool) -> None:
    await db.exec("CREATE TABLE people (id INTEGER PRIMARY KEY)")
    await db.exec("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, owner INTEGER)")
    await db.table("people").insert({"id": 1})
    for n, title in enumerate(("B", "a", "C"), 1):
        await db.table("books").insert({"id": n, "title": title, "owner": 1})
    query = db.table("books").select("books.id", raw_sql("lower(books.title) as lt"))
    if joined:
        query = query.join("people", "owner", "=", "id")
    first = await cursor_paginate_query(query, order_column="lt", per_page=2)
    second = await cursor_paginate_query(
        query, order_column="lt", per_page=2, cursor=first.next_cursor
    )
    assert [row["lt"] for row in (*first.items, *second.items)] == ["a", "b", "c"]
    assert set(second.items[0]) == {"id", "lt"}


async def test_a_condition_that_does_not_fit_its_column_is_an_error(db: DB) -> None:
    if db.dialect.name == "sqlite":
        pytest.skip("SQLite compares any value with any column.")
    await db.exec("CREATE TABLE seats (code TEXT, room INTEGER)")
    await db.table("seats").insert({"code": "a", "room": 1})
    with pytest.raises(DBError):
        await validate(
            _Code, {"code": "a"}, field("code", Unique("seats", where={"room": "zz"})), db=db
        )


class _Code(BaseModel):
    code: str


async def test_bytes_are_looked_up_as_the_text_that_was_sent(db: DB) -> None:
    class _Raw(BaseModel):
        code: bytes

    await db.exec("CREATE TABLE codes (code TEXT)")
    await db.table("codes").insert({"code": "a"})
    await validate(_Raw, {"code": "a"}, field("code", Exists("codes")), db=db)
    with pytest.raises(ValidationError):
        await validate(_Raw, {"code": "a"}, field("code", Unique("codes")), db=db)


async def test_an_empty_optional_field_needs_no_database() -> None:
    class _Optional(BaseModel):
        email: str | None = None
        emails: list[str | None] = []

    rules = (field("email", Unique("users")), field("emails.*", Exists("users", "email")))
    await validate(_Optional, {"emails": [None, None]}, *rules)


async def test_ignore_compares_text_by_the_type_of_the_key_on_sqlite(db: DB) -> None:
    if db.dialect.name != "sqlite":
        pytest.skip("PostgreSQL has no conversion from text here.")
    await db.exec("CREATE TABLE seats (id INTEGER PRIMARY KEY, code TEXT)")
    await db.table("seats").insert({"id": 1, "code": "a"})
    await validate(_Code, {"code": "a"}, field("code", Unique("seats", ignore="01")), db=db)
    with pytest.raises(ValidationError):
        await validate(_Code, {"code": "a"}, field("code", Unique("seats", ignore="2")), db=db)


async def test_a_distinct_join_must_select_what_it_is_sorted_by(db: DB) -> None:
    await db.exec("CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT)")
    await db.exec("CREATE TABLE books (id INTEGER PRIMARY KEY, owner INTEGER)")
    for n in (1, 2):
        await db.table("people").insert({"id": n, "name": f"n{n}"})
        await db.table("books").insert({"id": n, "owner": 1})
        await db.table("books").insert({"id": n + 2, "owner": 2})
    query = db.table("books").join("people", "owner", "=", "id").select("people.name").distinct()
    with pytest.raises(ValueError, match="distinct"):
        await cursor_paginate_query(query, order_column="people.name")
    page = await cursor_paginate_query(query, order_column="people.name", tie_breaker=None)
    assert page.items == [{"name": "n1"}, {"name": "n2"}]


async def test_a_cursor_may_end_in_a_null_from_a_joined_table(db: DB) -> None:
    await db.exec("CREATE TABLE posts (id INTEGER PRIMARY KEY, title TEXT)")
    await db.exec("CREATE TABLE notes (id INTEGER PRIMARY KEY, post_id INTEGER)")
    for number in (1, 2):
        await db.table("posts").insert({"id": number, "title": f"t{number}"})
    joined = db.table("posts").left_join("notes", "notes.post_id", "=", "posts.id")
    query = joined.select("posts.title")

    first = await cursor_paginate_query(
        query, order_column="posts.title", tie_breaker="notes.id", per_page=1
    )
    second = await cursor_paginate_query(
        query,
        order_column="posts.title",
        tie_breaker="notes.id",
        per_page=1,
        cursor=first.next_cursor,
    )

    assert [row["title"] for row in second.items] == ["t2"]
