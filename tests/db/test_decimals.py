"""Decimals, whole numbers and enums: the same values and answers on SQLite and PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import DeclarativeBase, Mapped, aliased, mapped_column

from karu import orm
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, open_db, raw
from karu.migrate._checks import find_problems
from karu.pagination import cursor_paginate_query
from karu.schema import Blueprint, Schema


class Base(orm.Model, DeclarativeBase):
    pass


class Status(StrEnum):
    DRAFT = "draft"
    SOLD = "sold"


class Item(Base):
    __tablename__ = "dec_items"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    price: Mapped[Decimal | None] = mapped_column(orm.Numeric(10, 2), default=None)
    plain: Mapped[Decimal | None] = mapped_column(default=None)
    stock: Mapped[int | None] = mapped_column(default=None)
    status: Mapped[Status | None] = mapped_column(default=None)


def _items(t: Blueprint) -> None:
    t.id()
    t.decimal("price").nullable()
    t.decimal("plain", 12, 4).nullable()
    t.integer("stock").nullable()
    t.string("status").nullable()


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr(db_url)))
    schema = Schema(database)
    try:
        await schema.drop_if_exists("dec_items")
        await schema.create("dec_items", _items)
        yield database
        await schema.drop_if_exists("dec_items")
    finally:
        await database.close()


@pytest.fixture
async def sqlite_db() -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    try:
        yield database
    finally:
        await database.close()


async def _fill(db: DB, *prices: str | None) -> None:
    rows = [{"price": None if price is None else Decimal(price)} for price in prices]
    await db.table("dec_items").insert_many(rows)


async def test_the_builder_returns_decimals_at_the_scale_of_the_column(db: DB) -> None:
    items = db.table("dec_items")
    await items.insert({"price": Decimal("19.9"), "plain": 3})
    row = await items.first()
    assert row is not None
    assert [str(row["price"]), str(row["plain"])] == ["19.90", "3.0000"]
    assert str(await items.value("price")) == "19.90"
    assert [str(price) for price in await items.pluck("price")] == ["19.90"]


@pytest.mark.parametrize(
    ("written", "stored"),
    [("2.675", "2.68"), ("-2.675", "-2.68"), ("0.005", "0.01"), ("1.004", "1.00")],
)
async def test_writes_round_half_up(db: DB, written: str, stored: str) -> None:
    items = db.table("dec_items")
    await items.insert({"price": Decimal(written)})
    await items.insert_many([{"price": Decimal(written)}])
    await items.insert({"price": 0})
    await items.where("price", 0).update({"price": Decimal(written)})
    async with db.session() as s:
        s.add(Item(price=Decimal(written)))
        await s.flush()
        assert {str(price) for price in await s.scalars(sa.select(Item.price))} == {stored}
    assert {str(price) for price in await items.pluck("price")} == {stored}
    assert await items.where("price", Decimal(stored)).count() == 4


async def test_adding_in_sql_does_not_drift(db: DB) -> None:
    await _fill(db, "0.10", "0.10", "0.10")
    items = db.table("dec_items")
    await items.where("id", 1).increment("price", Decimal("0.2"))
    await items.where("id", 2).increment("price", 0.2)
    async with db.session() as s:
        added = sa.update(Item).where(Item.id == 3).values(price=Item.price + Decimal("0.2"))
        await s.execute(added)
        assert (await s.scalars(sa.select(Item.id).where(Item.price == Decimal("0.3")))).all() == [
            1,
            2,
            3,
        ]
        assert str(await s.scalar(sa.select(Item.price + Item.price).limit(1))) == "0.60"
        doubled = sa.select((sa.func.avg(Item.price) * 2).label("doubled"))
        assert await s.scalar(doubled) == Decimal("0.6")
    assert await items.where("price", Decimal("0.3")).count() == 3


async def test_an_assigned_expression_does_not_drift(db: DB) -> None:
    await _fill(db, "0.10")
    async with db.session() as s:
        item = (await s.scalars(sa.select(Item))).one()
        item.price = Item.price + Decimal("0.2")
        await s.flush()
        await s.refresh(item)
        assert item.price == Decimal("0.30")


async def test_an_update_rounds_what_sql_calculates(db: DB) -> None:
    await _fill(db, "10.05", "0.35")
    async with db.session() as s:
        await s.execute(sa.update(Item).values(price=Item.price * Decimal("1.1")))
        await s.commit()
    assert await db.table("dec_items").order_by("id").pluck("price") == [
        Decimal("11.06"),
        Decimal("0.39"),
    ]


async def test_totals_are_exact(db: DB) -> None:
    await _fill(db, "0.10", "0.20", "0.30", "0.10", None)
    items = db.table("dec_items")
    totals = [await getattr(items, name)("price") for name in ("sum", "avg", "min", "max")]
    assert totals == [Decimal("0.7"), Decimal("0.175"), Decimal("0.1"), Decimal("0.3")]
    assert all(isinstance(total, Decimal) for total in totals)
    async with db.session() as s:
        total = sa.func.sum(Item.price)
        assert str(await s.scalar(sa.select(total))) == "0.70"
        assert await s.scalar(sa.select(total == Decimal("0.7")))
        assert await s.scalar(sa.select(sa.func.avg(Item.price))) == Decimal("0.175")
        grouped = sa.select(Item.price).group_by(Item.price).having(total == Decimal("0.2"))
        assert set(await s.scalars(grouped)) == {Decimal("0.1"), Decimal("0.2")}
        running = sa.select(total.over(order_by=Item.id)).where(Item.price.is_not(None))
        assert [str(value) for value in await s.scalars(running)] == [
            "0.10",
            "0.30",
            "0.60",
            "0.70",
        ]
        assert await s.scalar(sa.select(sa.func.sum(Item.price.distinct()))) == Decimal("0.6")


async def test_no_rows_have_no_total(db: DB) -> None:
    assert not await db.table("dec_items").sum("price")
    assert await db.table("dec_items").max("price") is None
    async with db.session() as s:
        assert await s.scalar(sa.select(sa.func.sum(Item.price))) is None


async def test_dividing_and_rounding_in_sql(db: DB) -> None:
    await _fill(db, "2.00")
    async with db.session() as s:
        assert await s.scalar(sa.select(sa.func.round(Item.price / 3, 2))) == Decimal("0.67")
        assert await s.scalar(sa.select(Item.price % Decimal("0.7"))) == Decimal("0.6")
        assert await s.scalar(sa.select(sa.func.round(Item.price * Decimal("1.3375"), 2))) == (
            Decimal("2.68")
        )
    with pytest.raises(DBError):
        async with db.session() as s:
            await s.scalar(sa.select(Item.price / 0))


async def test_decimals_sort_and_compare_as_numbers(db: DB) -> None:
    await _fill(db, "10.00", "9.50", "-1.00", "100.00")
    items = db.table("dec_items")
    ordered = [Decimal(n) for n in ("-1", "9.5", "10", "100")]
    assert await items.order_by("price").pluck("price") == ordered
    assert await items.where("price", ">", Decimal("9.5")).count() == 2
    async with db.session() as s:
        assert (await s.scalars(sa.select(Item.price).order_by(Item.price))).all() == ordered


@pytest.mark.parametrize("value", ["100000000", "-99999999.995", "1e30"])
async def test_a_decimal_that_does_not_fit_is_refused(db: DB, value: str) -> None:
    with pytest.raises(DBError):
        await db.table("dec_items").insert({"price": Decimal(value)})
    with pytest.raises(DBError):
        async with db.session() as s:
            s.add(Item(price=Decimal(value)))
    assert await db.table("dec_items").count() == 0


@pytest.mark.parametrize(
    ("column", "value"), [("price", "abc"), ("price", ""), ("stock", "abc"), ("stock", "")]
)
async def test_values_of_another_type_are_refused(db: DB, column: str, value: Any) -> None:
    items = db.table("dec_items")
    with pytest.raises(DBError):
        await items.insert({column: value})
    with pytest.raises(DBError):
        await items.insert_many([{column: value}])
    await items.insert({"id": 1})
    with pytest.raises(DBError):
        await items.where("id", 1).update({column: value})
    with pytest.raises(DBError):
        async with db.session() as s:
            s.add(Item(**{column: value}))
    assert await items.where_not_null(column).count() == 0


async def test_an_unknown_enum_value_is_refused_but_can_be_searched(db: DB) -> None:
    with pytest.raises(DBError, match="lost"):
        async with db.session() as s:
            s.add(Item(status="lost"))  # ty: ignore[invalid-argument-type]
    async with db.session() as s:
        s.add(Item(status="sold"))  # ty: ignore[invalid-argument-type]
        await s.flush()
        assert (await s.scalars(sa.select(Item.status))).all() == [Status.SOLD]
        assert (await s.scalars(sa.select(Item).where(Item.status == "lost"))).all() == []


async def test_raw_sql_on_sqlite_can_not_store_what_does_not_fit(sqlite_db: DB) -> None:
    db = sqlite_db
    await Schema(db).create("dec_items", _items)
    await _fill(db, "0.10")
    for value in ("price + 0.2", "'abc'", "1.005", "100000000", "x'00'"):
        with pytest.raises(DBError):
            await db.exec(f"UPDATE dec_items SET price = {value}")  # noqa: S608
    for stock in (1.5, raw("'abc'")):
        with pytest.raises(DBError):
            await db.table("dec_items").insert({"stock": stock})
    await db.exec("UPDATE dec_items SET price = decimal_add(price, 0.2)")
    assert await db.table("dec_items").value("price") == Decimal("0.30")
    await db.exec("UPDATE dec_items SET price = round(price + 0.2, 2)")
    assert await db.table("dec_items").value("price") == Decimal("0.50")


async def test_sqlite_refuses_digits_it_can_not_keep(sqlite_db: DB) -> None:
    db = sqlite_db
    await Schema(db).create("t", lambda t: (t.id(), t.decimal("amount", 30, 10)))
    amounts = db.table("t")
    await amounts.insert({"amount": Decimal("12345.6789012345")})
    assert await amounts.value("amount") == Decimal("12345.6789012345")
    with pytest.raises(DBError, match=r"15 digits.*PostgreSQL"):
        await amounts.insert({"amount": Decimal("1234567890.1234567891")})


async def test_every_amount_of_15_digits_comes_back(sqlite_db: DB) -> None:
    db = sqlite_db
    await Schema(db).create("t", lambda t: (t.id(), t.decimal("amount", 15, 2)))
    written = [Decimal(n * 7919 + 9_999_999_000_000_01) / 1000 for n in range(400)]
    written = [value.quantize(Decimal("0.01")) for value in written]
    written += [Decimal("9999999999999.99"), Decimal("-9999999999999.99"), Decimal("0.01")]
    await db.table("t").insert_many([{"amount": value} for value in written])
    assert await db.table("t").order_by("id").pluck("amount") == written
    assert await db.table("t").where("id", "<=", 9).sum("amount") == sum(written[:9])


async def test_a_total_with_too_many_digits_is_refused(sqlite_db: DB) -> None:
    db = sqlite_db
    await Schema(db).create("t", lambda t: (t.id(), t.decimal("amount", 15, 2)))
    await db.table("t").insert_many([{"amount": Decimal("9999999999999.99")}] * 99)
    with pytest.raises(DBError):
        await db.table("t").sum("amount")


async def test_new_and_changed_columns_keep_their_rule(sqlite_db: DB) -> None:
    db, schema = sqlite_db, Schema(sqlite_db)
    await schema.create("t", lambda t: (t.id(), t.decimal("a", 6, 2), t.string("name")))
    await schema.alter("t", lambda t: t.decimal("b", 8, 3).default(0))
    await schema.alter("t", lambda t: t.rename_column("a", "c"))
    await schema.alter("t", lambda t: t.decimal("c", 10, 4).change())
    await schema.alter("t", lambda t: t.string("name", 50).change())
    await db.table("t").insert({"c": Decimal("1.2345"), "name": "x"})
    row = await db.table("t").first()
    assert row is not None
    assert [str(row["b"]), str(row["c"])] == ["0.000", "1.2345"]
    for change in ("b = 0.1 + 0.2", "b = 'x'", "c = 0.00001", "c = 'x'", "c = 1000000"):
        with pytest.raises(DBError):
            await db.exec(f"UPDATE t SET {change}")  # noqa: S608
    await schema.alter("t", lambda t: t.string("c").change())
    await db.exec("UPDATE t SET c = 'text'")


async def test_a_021_database_is_read_as_it_is_and_checked(sqlite_db: DB) -> None:
    """0.2.1 made plain NUMERIC and INTEGER columns, and left drift and text in them."""
    db = sqlite_db
    await db.exec(
        "CREATE TABLE dec_items (id INTEGER PRIMARY KEY, price NUMERIC(10, 2), "
        "plain NUMERIC(12, 4), stock INTEGER, status VARCHAR(255))"
    )
    await db.exec(
        "INSERT INTO dec_items (price, stock) VALUES (19.9, 1), (0.1 + 0.2, 2), ('abc', 'many'), "
        "(5, NULL)"
    )
    before = await db.select("SELECT *, typeof(price) FROM dec_items")

    for total in ("sum", "avg", "max"):
        with pytest.raises(DBError, match=r"dec_items\.price.*migrate:check"):
            await getattr(db.table("dec_items"), total)("price")
    items = db.table("dec_items").order_by("id")
    assert [str(price) for price in await items.pluck("price")] == [
        "19.90",
        "0.30000000000000004",
        "abc",
        "5.00",
    ]
    problems = await find_problems(db)
    assert len(problems) == 2
    assert "2 value(s) of 'price' are not a valid decimal(10, 2)" in problems[0]
    assert "1 value(s) of 'stock' are not a valid integer" in problems[1]
    assert await db.select("SELECT *, typeof(price) FROM dec_items") == before

    schema = Schema(db)
    with pytest.raises(DBError):
        await schema.alter("dec_items", lambda t: t.decimal("price").nullable().change())
    with pytest.raises(DBError):
        await schema.alter("dec_items", lambda t: t.integer("stock").nullable().change())
    assert await db.select("SELECT *, typeof(price) FROM dec_items") == before

    # The repair that the guide shows.
    await db.exec("UPDATE dec_items SET price = NULL, stock = NULL WHERE price = 'abc'")
    await schema.alter("dec_items", lambda t: t.decimal("price").nullable().change())
    assert await find_problems(db) == []
    assert await items.pluck("price") == [Decimal("19.9"), Decimal("0.3"), None, Decimal(5)]
    with pytest.raises(DBError):
        await db.exec("UPDATE dec_items SET price = 0.1 + 0.2")


async def test_core_statements_round_what_they_calculate(db: DB) -> None:
    await _fill(db, "10.05")
    table, raised = Item.__table__, Item.price * Decimal("1.1")
    assert isinstance(table, sa.Table)
    literal = sa.literal(Decimal("1.005"))
    async with db.session() as s:
        await s.execute(sa.update(table).values(price=raised))
        assert await s.scalar(sa.select(Item.price)) == Decimal("11.06")
        await s.execute(sa.update(Item).values({"price": literal}))
        assert await s.scalar(sa.select(Item.price)) == Decimal("1.01")
        await s.execute(sa.insert(table).values([{"price": literal}, {"price": literal * 3}]))
        prices = sa.select(Item.price).order_by(Item.id)
        assert (await s.scalars(prices)).all() == [Decimal(n) for n in ("1.01", "1.01", "3.02")]
        insert = sqlite.insert if db.dialect.name == "sqlite" else postgresql.insert
        upsert = insert(table).values(id=1, price=Decimal("0.5"))
        added = {"price": table.c.price * Decimal("1.5")}
        await s.execute(upsert.on_conflict_do_update(index_elements=["id"], set_=added))
        assert await s.scalar(prices) == Decimal("1.52")


async def test_a_whole_decimal_divides_in_raw_sql(db: DB) -> None:
    await _fill(db, "5.00")
    half = await db.select("SELECT price / :n AS half FROM dec_items", {"n": Decimal(2)})
    assert half[0]["half"] == 2.5


async def test_a_default_is_rounded_or_refused(db: DB) -> None:
    schema = Schema(db)
    await schema.alter("dec_items", lambda t: t.decimal("rate").default(Decimal("0.125")))
    await db.table("dec_items").insert({"id": 1})
    assert await db.table("dec_items").value("rate") == Decimal("0.13")
    with pytest.raises(ValueError, match="too large"):
        await schema.alter("dec_items", lambda t: t.decimal("r", 3, 2).default(10))


async def test_changing_a_column_to_a_decimal_rounds_it(db: DB) -> None:
    schema = Schema(db)
    await schema.alter("dec_items", lambda t: t.float_("size").nullable())
    await db.table("dec_items").insert({"size": 0.1 + 0.2, "plain": Decimal("1.2350")})
    await schema.alter(
        "dec_items",
        lambda t: (
            t.decimal("size").nullable().change(),
            t.decimal("plain", 10, 2).nullable().change(),
        ),
    )
    row = await db.table("dec_items").first()
    assert row is not None
    assert [str(row["size"]), str(row["plain"])] == ["0.30", "1.24"]
    await db.table("dec_items").insert({"plain": Decimal(99_999_999)})
    with pytest.raises(DBError):
        await schema.alter("dec_items", lambda t: t.decimal("plain", 5, 2).nullable().change())
    assert await db.table("dec_items").max("plain") == 99_999_999


async def test_a_calculated_column_has_no_rule(sqlite_db: DB) -> None:
    db, schema = sqlite_db, Schema(sqlite_db)
    await schema.create(
        "t", lambda t: (t.id(), t.decimal("p"), t.decimal("total").generated_as("p * 1.1"))
    )
    await schema.alter("t", lambda t: t.decimal("total", 12, 2).nullable().change())
    await db.table("t").insert({"p": Decimal("19.99")})


async def test_a_renamed_column_keeps_its_rule_beside_a_new_one(sqlite_db: DB) -> None:
    db, schema = sqlite_db, Schema(sqlite_db)
    await schema.create("t", lambda t: (t.id(), t.decimal("a").nullable(), t.string("x")))
    await schema.alter("t", lambda t: t.rename_column("a", "c"))
    await schema.alter("t", lambda t: t.decimal("a").nullable())
    await schema.alter("t", lambda t: t.string("x", 20).change())
    for column in ("a", "c"):
        with pytest.raises(DBError):
            await db.table("t").insert({"x": "", column: raw("'abc'")})


async def test_a_change_by_another_process_is_noticed(tmp_path: Path) -> None:
    config = DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'app.db'}"))
    app, migration = open_db(config), open_db(config)
    try:
        await Schema(app).create("t", lambda t: (t.id(), t.decimal("p", 10, 2)))
        await app.table("t").insert({"p": 1})
        await Schema(migration).alter("t", lambda t: t.decimal("p", 10, 4).change())
        await app.table("t").insert({"p": Decimal("1.2345")})
        assert await migration.table("t").max("p") == Decimal("1.2345")
    finally:
        await app.close()
        await migration.close()


async def test_a_cursor_passes_a_value_that_drifted(sqlite_db: DB) -> None:
    db = sqlite_db
    await db.exec("CREATE TABLE t (id INTEGER PRIMARY KEY, price NUMERIC(10, 2))")
    await db.exec("INSERT INTO t (price) VALUES (0.1 + 0.2), (0.5), (0.7)")
    seen, cursor = [], None
    for _ in range(3):
        page = await cursor_paginate_query(
            db.table("t"), order_column="price", per_page=1, cursor=cursor
        )
        seen += [row["id"] for row in page.items]
        cursor = page.next_cursor
    assert seen == [1, 2, 3]
    assert cursor is None


async def test_a_key_that_is_not_a_number_finds_nothing(sqlite_db: DB) -> None:
    await Schema(sqlite_db).create("dec_items", _items)
    async with sqlite_db.session() as s:
        for key in ("abc", "1e10000000"):
            assert await s.get(Item, key) is None


async def test_statements_refuse_what_the_column_can_not_hold(sqlite_db: DB) -> None:
    await Schema(sqlite_db).create("dec_items", _items)
    await _fill(sqlite_db, "1.00")
    for model in (Item, aliased(Item), Item.__table__):
        async with sqlite_db.session() as s:
            await s.execute(sa.update(model).values(price=Decimal("2.505")))  # ty: ignore[invalid-argument-type]
            assert await s.scalar(sa.select(Item.price)) == Decimal("2.51")
        for value in (Decimal("123456789"), sa.literal(Decimal("123456789"))):
            with pytest.raises(DBError, match="too large"):
                async with sqlite_db.session() as s:
                    await s.execute(sa.update(model).values(price=value))  # ty: ignore[invalid-argument-type]


async def test_every_row_of_named_parameters_is_rounded(db: DB) -> None:
    names = [sa.bindparam(name) for name in ("a", "b", "c")]
    async with db.session() as s:
        statement = sa.insert(Item).values([{"price": name} for name in names])
        values = {"a": Decimal("1.005"), "b": Decimal("2.505"), "c": None}
        await (await s.connection()).execute(statement, values)
        prices = await s.scalars(sa.select(Item.price).order_by(Item.id))
        assert prices.all() == [Decimal("1.01"), Decimal("2.51"), None]
