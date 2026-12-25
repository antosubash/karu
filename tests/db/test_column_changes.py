"""Changing the type of a column converts every value, or stops and changes nothing."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, open_db
from karu.schema import Blueprint, ColumnDef, Schema

type Column = Callable[[Blueprint], ColumnDef]


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(database).drop_if_exists("changes")
        yield database
        await Schema(database).drop_if_exists("changes")
    finally:
        await database.close()


@pytest.fixture
async def sqlite_db() -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    try:
        yield database
    finally:
        await database.close()


async def _change(db: DB, old: Column, value: Any, new: Column, using: str | None = None) -> Any:
    s = Schema(db)
    await s.create("changes", lambda t: (t.id(), old(t).nullable()))
    await db.table("changes").insert_many([{"v": value}, {"v": None}])
    await s.alter("changes", lambda t: new(t).nullable().change(using=using))
    first, second = await db.table("changes").order_by("id").pluck("v")
    assert second is None
    return first


def _text(t: Blueprint) -> ColumnDef:
    return t.string("v")


@pytest.mark.parametrize(
    ("value", "new"),
    [
        ("abc", lambda t: t.integer("v")),
        ("12abc", lambda t: t.integer("v")),
        ("", lambda t: t.integer("v")),
        ("abc", lambda t: t.decimal("v")),
        ("abc", lambda t: t.float_("v")),
        ("abc", lambda t: t.boolean("v")),
        ("abc", lambda t: t.date("v")),
        ("2026-02-31", lambda t: t.date("v")),
        ("2026", lambda t: t.date("v")),
        ("now", lambda t: t.timestamp_tz("v")),
        ("2026-01-01 25:00:00", lambda t: t.datetime("v")),
        ("2026-01-01 24:00:00x", lambda t: t.datetime("v")),
        ("2026-01-02 03:04:05x", lambda t: t.date("v")),
        ("9999-12-31T23:59:59-05:00", lambda t: t.date("v")),
        ("noon", lambda t: t.time("v")),
        ("{oops", lambda t: t.json("v")),
    ],
)
async def test_text_that_does_not_fit_stops_the_change(db: DB, value: str, new: Column) -> None:
    with pytest.raises(DBError) as raised:
        await _change(db, _text, value, new)
    if db.dialect.name == "sqlite":
        assert "changes.v" in str(raised.value)
        assert "using=" in str(raised.value)
    assert await db.table("changes").order_by("id").pluck("v") == [value, None]


@pytest.mark.parametrize(
    ("value", "new", "expected"),
    [
        ("42", lambda t: t.integer("v"), 42),
        ("12.5", lambda t: t.decimal("v"), Decimal("12.50")),
        ("3.14159265358979323846", lambda t: t.decimal("v"), Decimal("3.14")),
        ("2026-01-02", lambda t: t.date("v"), date(2026, 1, 2)),
        ("2026-01-02T00:00:00+00:00", lambda t: t.date("v"), date(2026, 1, 2)),
        ("2026-01-02 03:04:05", lambda t: t.datetime("v"), datetime(2026, 1, 2, 3, 4, 5)),
        (
            "2026-01-02T23:00:00-05:00",
            lambda t: t.timestamp_tz("v"),
            datetime(2026, 1, 3, 4, tzinfo=UTC),
        ),
        (
            "2026-01-02 03:04:05",
            lambda t: t.timestamp_tz("v"),
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        ),
        ("abc", lambda t: t.binary("v"), b"abc"),
        ("03:04:05", lambda t: t.time("v"), time(3, 4, 5)),
        ('{"a": 1}', lambda t: t.json("v"), '{"a": 1}'),
    ],
)
async def test_sqlite_converts_text_that_fits(
    sqlite_db: DB, value: str, new: Column, expected: Any
) -> None:
    assert await _change(sqlite_db, _text, value, new) == expected


@pytest.mark.parametrize(
    ("old", "value", "new", "expected"),
    [
        (lambda t: t.integer("v"), 5, _text, "5"),
        (lambda t: t.decimal("v"), 5, _text, "5.00"),
        (lambda t: t.decimal("v", 18, 0), 123456789012345678, _text, "123456789012345678"),
        (lambda t: t.boolean("v"), True, _text, "true"),
        (lambda t: t.date("v"), date(2026, 1, 2), _text, "2026-01-02"),
        (lambda t: t.integer("v"), 5, lambda t: t.decimal("v", 8, 3), Decimal("5.000")),
        (lambda t: t.integer("v"), 5, lambda t: t.big_integer("v"), 5),
        (
            lambda t: t.date("v"),
            date(2026, 1, 2),
            lambda t: t.datetime("v"),
            datetime(2026, 1, 2),
        ),
        (
            lambda t: t.timestamp_tz("v"),
            datetime(2026, 1, 2, 3, tzinfo=UTC),
            lambda t: t.date("v"),
            date(2026, 1, 2),
        ),
    ],
)
async def test_other_types_convert_alike(
    db: DB, old: Column, value: Any, new: Column, expected: Any
) -> None:
    assert await _change(db, old, value, new) == expected


async def test_using_says_how_to_convert(db: DB) -> None:
    using = "CAST(replace(v, ' EUR', '') AS NUMERIC)"
    price = await _change(db, _text, "12.50 EUR", lambda t: t.decimal("v"), using)
    assert price == Decimal("12.50")


async def test_using_may_contain_a_percent_sign(db: DB) -> None:
    using = "CASE WHEN v LIKE '%5%' THEN 1 END"
    assert await _change(db, _text, "152", lambda t: t.integer("v"), using) == 1


async def test_text_with_more_digits_than_sqlite_keeps_is_refused(sqlite_db: DB) -> None:
    for value, digits in (("12345678901234567891", (20, 0)), ("1234567890.1234567891", (20, 10))):
        await Schema(sqlite_db).drop_if_exists("changes")
        with pytest.raises(DBError, match="not a valid decimal"):
            await _change(sqlite_db, _text, value, lambda t, d=digits: t.decimal("v", *d))


async def test_using_keeps_the_day_of_a_moment(db: DB) -> None:
    moment = datetime(2026, 1, 2, 3)
    day = await _change(db, lambda t: t.datetime("v"), moment, lambda t: t.date("v"), "v")
    assert day == date(2026, 1, 2)


@pytest.mark.parametrize("kind", ["date", "datetime", "time"])
async def test_a_change_that_keeps_the_type_keeps_every_value(sqlite_db: DB, kind: str) -> None:
    db, s = sqlite_db, Schema(sqlite_db)
    await s.create("changes", lambda t: (t.id(), getattr(t, kind)("v")))
    await db.exec("INSERT INTO changes (v) VALUES ('soon')")
    await s.alter("changes", lambda t: getattr(t, kind)("v").nullable().change())
    assert await db.scalar("SELECT v FROM changes") == "soon"
    with pytest.raises(DBError, match="such as 'soon'"):
        await s.alter("changes", lambda t: t.decimal("v").change())


async def test_a_column_name_may_end_in_an_underscore(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("changes", lambda t: (t.id(), t.string("type_")))
    await sqlite_db.table("changes").insert({"type_": "12.5"})
    await s.alter("changes", lambda t: t.decimal("type_").change())
    assert await sqlite_db.table("changes").value("type_") == Decimal("12.50")


async def test_what_using_gives_is_checked(sqlite_db: DB) -> None:
    for using, new in (("'x' || v", "integer"), ("'10:' || v", "date")):
        await Schema(sqlite_db).drop_if_exists("changes")
        with pytest.raises(DBError, match=r"changes\.v"):
            await _change(sqlite_db, _text, "1", lambda t, new=new: getattr(t, new)("v"), using)


async def test_a_number_with_a_fraction_does_not_become_an_integer(sqlite_db: DB) -> None:
    with pytest.raises(DBError, match="not a valid integer"):
        await _change(sqlite_db, lambda t: t.float_("v"), 1.5, lambda t: t.integer("v"))


async def test_a_generated_column_takes_no_using(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("changes", lambda t: (t.id(), t.integer("v").generated_as("id * 2")))
    with pytest.raises((DBError, ValueError), match="generated"):
        await s.alter("changes", lambda t: t.big_integer("v").change(using="id"))


async def test_using_fills_every_row_of_a_table_with_one_column(db: DB) -> None:
    s = Schema(db)
    await s.create("changes", lambda t: t.string("v"))
    await db.table("changes").insert_many([{"v": "a"}, {"v": "b"}])
    await s.alter("changes", lambda t: t.integer("v").change(using="7"))
    assert await db.table("changes").pluck("v") == [7, 7]
