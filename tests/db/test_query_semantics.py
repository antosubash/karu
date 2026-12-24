"""The builder changes and counts exactly the rows a query describes, on both databases."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import (
    DB,
    JSON,
    DBError,
    NotNullViolationError,
    UniqueViolationError,
    is_connection_lost,
    open_db,
    raw,
)
from karu.schema import Schema

_UUID = "6f1b0a3e-0000-4000-8000-000000000001"
_AT = datetime(2026, 1, 1, 23, tzinfo=UTC)


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr(db_url)))
    schema = Schema(database)
    try:
        await schema.create(
            "qs_users",
            lambda t: (
                t.big_integer("id").primary(),
                t.string("name"),
                t.integer("org"),
                t.uuid("key").nullable(),
                t.timestamp_tz("at").nullable(),
                t.date("day").nullable(),
                t.binary("blob").nullable(),
                t.jsonb("meta").nullable(),
                t.decimal("amount").nullable(),
            ),
        )
        await schema.create(
            "qs_posts",
            lambda t: (t.big_integer("id").primary(), t.integer("user_id"), t.string("title")),
        )
        full = {"key": _UUID, "at": _AT, "day": date(2026, 1, 1), "blob": b"x"}
        await database.table("qs_users").insert(
            {"id": 1, "name": "ann", "org": 0, "amount": Decimal("1.5"), **full}
        )
        await database.table("qs_users").insert_many(
            [{"id": 2, "name": "bob", "org": 1}, {"id": 3, "name": "cy", "org": 1}]
        )
        await database.table("qs_posts").insert_many(
            [{"id": i, "user_id": 1 if i < 5 else 2, "title": "t" * i} for i in range(1, 7)]
        )
        yield database
    finally:
        await database.close()


async def test_writes_refuse_state_they_would_ignore(db: DB) -> None:
    posts = db.table("qs_posts")
    ignored = {
        r"limit\(\)": posts.order_by("id").limit(2),
        r"offset\(\)": posts.offset(1),
        r"group_by\(\)": posts.group_by("user_id"),
        r"having\(\)": posts.having("user_id", ">", 1),
        r"distinct\(\)": posts.distinct(),
    }
    for name, query in ignored.items():
        with pytest.raises(ValueError, match=name):
            await query.delete()
        with pytest.raises(ValueError, match=name):
            await query.update({"title": "x"})
        with pytest.raises(ValueError, match=name):
            await query.increment("user_id")
    assert await posts.where("title", "x").count() == 0
    assert await posts.count() == 6
    # The documented way to change the first rows only.
    first = posts.select("id").order_by("id").limit(2)
    assert await posts.where_in("id", first).delete() == 2
    assert await posts.order_by("id").pluck("id") == [3, 4, 5, 6]


async def test_writes_refuse_filters_on_another_table(db: DB) -> None:
    posts = db.table("qs_posts")
    for query in (
        posts.where("qs_users.id", 1),
        posts.where_in("qs_users.id", [1]),
        posts.where_null("qs_users.key"),
        posts.where_full_text(["title", "qs_users.name"], "ann"),
    ):
        with pytest.raises(ValueError, match="can't filter on 'qs_users"):
            await query.delete()
    assert await posts.where("qs_posts.id", 1).delete() == 1
    assert await posts.count() == 5


async def test_write_subqueries_correlate_with_the_written_table(db: DB) -> None:
    owner = db.table("qs_users").where_raw("qs_users.id = qs_posts.user_id").where("name", "bob")
    assert await db.table("qs_posts").where_exists(owner).update({"title": "bob's"}) == 2
    long_titles = db.table("qs_users").where("qs_posts.id", ">", 5)
    assert await db.table("qs_posts").where_exists(long_titles).delete() == 1


async def test_raw_filters_cannot_escape_other_conditions(db: DB) -> None:
    users = db.table("qs_users")
    either = "name = 'ann' or name = 'bob'"
    assert await users.where_raw(either).where("org", 1).pluck("name") == ["bob"]
    assert await users.where("org", 1).where(raw(either)).pluck("name") == ["bob"]


async def test_raw_expressions_can_be_compared(db: DB) -> None:
    posts = db.table("qs_posts")
    assert await posts.where(raw("length(title)"), ">", 4).count() == 2
    assert await posts.where("id", 1).or_where(raw("length(title)"), 6).count() == 2
    with pytest.raises(TypeError, match="needs a value"):
        posts.where("title")


async def test_aggregates_cover_distinct_grouped_and_union_queries(db: DB) -> None:
    posts = db.table("qs_posts")
    distinct = posts.select("user_id").distinct()
    assert await distinct.count() == 2
    assert await distinct.sum("user_id") == 3
    grouped = posts.group_by("user_id")
    assert await grouped.count() == 2
    busy = posts.select("user_id", raw("count(*) as n")).group_by("user_id").having("n", ">", 2)
    assert await busy.count() == 1
    assert await busy.exists()
    assert not await busy.where("user_id", 2).exists()
    union = posts.select("id").union_all(db.table("qs_users").select("id"))
    assert await union.count() == 9
    assert await union.max("id") == 6
    assert await union.exists()
    assert await union.lock_for_update().count() == 9


async def test_unions_order_and_limit_the_whole_result(db: DB) -> None:
    posts, users = db.table("qs_posts").select("id"), db.table("qs_users").select("id")
    ordered = posts.union_all(users).order_by("id", "desc")
    assert [r["id"] for r in await ordered.limit(3).get()] == [6, 5, 4]
    assert [r["id"] for r in await ordered.limit(2).offset(5).get()] == [2, 2]
    newest = posts.order_by("id", "desc").limit(1)
    assert sorted([r["id"] for r in await users.union(newest).get()]) == [1, 2, 3, 6]
    chained = users.union(posts).union(users.where("id", 1))
    assert len(await chained.get()) == 6
    mixed = users.union(posts).union_all(users)
    assert len(await mixed.get()) == 9
    with pytest.raises(ValueError, match="lock_for_update"):
        await posts.union(users).lock_for_update().get()


async def test_having_and_order_by_accept_aliases_and_raw(db: DB) -> None:
    per_user = db.table("qs_posts").select("user_id", raw("count(*) as n")).group_by("user_id")
    assert [r["n"] for r in await per_user.order_by("n", "desc").get()] == [4, 2]
    assert [r["user_id"] for r in await per_user.having("n", ">", 2).get()] == [1]
    assert [r["user_id"] for r in await per_user.having(raw("count(*) < 3")).get()] == [2]
    assert [r["user_id"] for r in await per_user.having(raw("count(*)"), "<", 3).get()] == [2]
    with pytest.raises(TypeError, match="operator and a value"):
        per_user.having("n", 2)
    longest = db.table("qs_posts").order_by(raw("length(title)"), "desc")
    assert await longest.value("id") == 6


async def test_chunk_stops_at_the_query_limit(db: DB) -> None:
    sizes: list[int] = []
    await db.table("qs_posts").order_by("id").limit(3).chunk(2, lambda b: sizes.append(len(b)))
    assert sizes == [2, 1]
    await (
        db.table("qs_posts")
        .order_by("id")
        .limit(4)
        .offset(1)
        .chunk(2, lambda b: sizes.append(b[0]["id"]))
    )
    assert sizes == [2, 1, 2, 4]


@pytest.mark.parametrize(
    ("col", "value"),
    [
        ("key", _UUID),
        ("key", UUID(_UUID)),
        ("at", _AT),
        ("day", date(2026, 1, 1)),
        ("blob", b"x"),
        ("amount", Decimal("1.5")),
        ("id", "1"),
        ("name", "ann"),
    ],
)
async def test_filters_match_every_column_type(db: DB, col: str, value: Any) -> None:
    if db.dialect.name == "sqlite" and isinstance(value, UUID):
        pytest.skip("sqlite3 does not bind UUID objects")
    users = db.table("qs_users")
    assert await users.where(col, value).pluck("id") == [1]
    assert await users.where_in(col, [value, value]).pluck("id") == [1]
    assert await users.where_between(col, value, value).pluck("id") == [1]
    assert 1 not in await users.where_not_in(col, [value]).pluck("id")


async def test_where_in_takes_mixed_numbers(db: DB) -> None:
    users = db.table("qs_users")
    assert await users.where_in("amount", [1, 1.5]).pluck("id") == [1]
    assert await users.where_not_in("id", [1, 2.0]).pluck("id") == [3]


async def test_json_values_can_be_compared(db: DB) -> None:
    users = db.table("qs_users")
    await users.where("id", 1).update({"meta": JSON({"a": 1})})
    assert await users.where("meta", JSON({"a": 1})).pluck("id") == [1]


async def test_aware_datetimes_compare_across_offsets(db: DB) -> None:
    users = db.table("qs_users")
    eastern = timezone(timedelta(hours=-5))
    later = datetime(2026, 1, 1, 20, tzinfo=eastern)  # 01:00 UTC on the next day
    assert await users.where("at", ">", later).count() == 0
    assert await users.where("at", "<", later).count() == 1
    await users.where("id", 2).update({"at": later})
    row = await users.where("id", 2).sole()
    assert row["at"] == later


async def test_large_batches_fit_the_drivers_parameter_limits(db: DB) -> None:
    posts = db.table("qs_posts")

    def rows(first: int) -> list[dict[str, Any]]:
        return [{"id": first + i, "user_id": 1, "title": "n"} for i in range(24_000)]

    result = await posts.upsert(rows(1), ["id"], ["title"])
    assert result.rowcount == 24_000
    ids = await posts.insert_many(rows(30_000), returning=("id",))
    assert ids.rowcount == len(ids.rows) == 24_000


async def test_rowcounts_are_real_on_every_write(db: DB) -> None:
    posts = db.table("qs_posts")
    row = {"id": 50, "user_id": 1, "title": "new"}
    assert (await posts.insert(row)).rowcount == 1
    both = [row, {**row, "id": 51}]
    assert (await posts.upsert(both, ["id"])).rowcount == 1
    kept = await posts.upsert([{**row, "id": 51}, {**row, "id": 52}], ["id"], returning=("id",))
    assert kept.rowcount == 1
    assert [r["id"] for r in kept.rows] == [52]


async def test_row_data_does_not_change_how_errors_are_read(db: DB) -> None:
    text = "unique constraint failed: connection is closed"
    with pytest.raises(NotNullViolationError) as caught:
        await db.table("qs_posts").insert({"id": 90, "title": text})
    assert not is_connection_lost(caught.value.__cause__ or caught.value)


async def test_computed_values_compare_with_decimals(db: DB) -> None:
    users = db.table("qs_users")
    assert await users.where(raw("amount * 2"), ">", Decimal("2.5")).pluck("id") == [1]
    totals = users.select("org", raw("sum(amount) as total")).group_by("org")
    assert len(await totals.having("total", ">", Decimal("1.25")).get()) == 1
    assert len(await totals.having("total", "<", Decimal("1.25")).get()) == 0


async def test_column_aggregates_need_the_column_in_the_rows(db: DB) -> None:
    posts = db.table("qs_posts")
    assert await posts.distinct().count("user_id") == 2
    joined = posts.join("qs_users", "user_id", "=", "id")
    assert await joined.distinct().count("qs_posts.id") == 6
    with pytest.raises(ValueError, match="Select 'title'"):
        await posts.select("user_id").distinct().max("title")
    with pytest.raises(ValueError, match="Select 'id'"):
        await posts.group_by("user_id").max("id")


async def test_a_failed_batch_leaves_nothing_behind(db: DB) -> None:
    posts = db.table("qs_posts")
    row = {"user_id": 1, "title": "n"}
    async with db.transaction():
        await posts.insert({"id": 100, **row})
        with pytest.raises(UniqueViolationError):
            async with db.transaction():
                await posts.insert_many([{"id": 101, **row}, {"id": 100, **row}])
        if db.dialect.name == "sqlite":  # PostgreSQL needs the savepoint above to go on
            with pytest.raises(UniqueViolationError):
                await posts.insert_many([{"id": 101, **row}, {"id": 100, **row}])
    assert await posts.where("id", ">=", 100).pluck("id") == [100]


async def test_batches_accept_sql_expressions(db: DB) -> None:
    posts = db.table("qs_posts")
    rows = [{"id": i, "user_id": 1, "title": sa.func.upper("n")} for i in (100, 101)]
    assert (await posts.insert_many(rows)).rowcount == 2
    assert (await posts.upsert(rows, ["id"], ["title"])).rowcount == 2
    assert await posts.where("title", "N").count() == 2


async def test_exists_keeps_the_row_lock(db: DB) -> None:
    sent: list[str] = []
    db.on_query(lambda event: sent.append(event.sql))
    assert await db.table("qs_posts").where("id", 1).lock_for_update().exists()
    assert ("FOR UPDATE" in sent[-1]) is (db.dialect.name == "postgresql")


async def test_raw_sql_takes_datetimes_and_decimals(db: DB) -> None:
    await Schema(db).create("events", lambda t: (t.id(), t.timestamp_tz("at"), t.decimal("price")))
    at = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=2)))
    await db.table("events").insert({"id": 1, "at": at, "price": Decimal("1.50")})
    params = {"at": at, "price": Decimal("1.50")}
    assert await db.scalar("SELECT id FROM events WHERE at = :at", {"at": at}) == 1
    assert await db.scalar("SELECT id FROM events WHERE price = :p", {"p": Decimal("1.50")}) == 1
    raw_filter = raw("at = :at AND price = :price", params)
    assert await db.table("events").where_raw(raw_filter.sql, params).count() == 1
    assert await db.table("events").where(raw_filter).count() == 1


async def test_sqlite_writes_that_read_first_wait_for_each_other(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'w.db'}")))
    await Schema(db).create("counters", lambda t: (t.id(), t.integer("n")))
    await db.table("counters").insert({"id": 1, "n": 0})

    async def add_one(conn: Any) -> None:
        n = (await conn.exec_driver_sql("SELECT n FROM counters")).scalar()
        await asyncio.sleep(0.01)
        await conn.exec_driver_sql("UPDATE counters SET n = ?", (n + 1,))

    await asyncio.gather(*(db._run_write(add_one, sql_hint="ADD") for _ in range(4)))
    assert await db.table("counters").value("n") == 4
    await db.close()


async def _numbers(db: DB) -> Any:
    await Schema(db).create("numbers", lambda t: (t.id(), t.integer("a"), t.integer("b")))
    await db.table("numbers").insert_many([{"id": i, "a": i, "b": i} for i in range(1, 6)])
    return db.table("numbers")


async def test_decimals_in_raw_sql_compare_with_expressions(db: DB) -> None:
    numbers = await _numbers(db)
    assert await numbers.where_raw("a * 1.5 > :x", {"x": Decimal(3)}).count() == 3
    sql = "SELECT count(*) FROM numbers WHERE a * 1.5 > :x"
    assert await db.scalar(sql, {"x": Decimal(3)}) == 3
    grouped = numbers.select("b", raw("sum(a) as total")).group_by("b")
    assert len(await grouped.having(raw("sum(a) > :m", {"m": Decimal(3)})).get()) == 2
    assert len(await grouped.having("total", ">", Decimal(3)).get()) == 2


async def test_raw_fragments_may_share_a_parameter_name(db: DB) -> None:
    numbers = await _numbers(db)
    both = numbers.where_raw("a = :x", {"x": 1}).where_raw("b = :x", {"x": 2})
    assert await both.count() == 0


async def test_aliases_survive_exists_pluck_and_value(db: DB) -> None:
    totals = (await _numbers(db)).select("id", raw("a + b as total")).order_by("total", "desc")
    assert await totals.exists()
    assert await totals.pluck("id") == [5, 4, 3, 2, 1]
    assert await totals.pluck("total") == [10, 8, 6, 4, 2]
    assert await totals.value("total") == 10
    counts = db.table("numbers").select("a", raw("count(*) as n")).group_by("a")
    assert len(await counts.having("n", ">=", 1).pluck("a")) == 5


async def test_columns_compare_with_sql_expressions(db: DB) -> None:
    numbers = await _numbers(db)
    assert await numbers.where("a", "<", sa.func.abs(-3)).count() == 2


async def test_joined_tables_with_the_same_column_need_a_select(db: DB) -> None:
    joined = (await _numbers(db)).join("qs_users", "numbers.id", "=", "qs_users.id")
    with pytest.raises(DBError, match="Ambiguous"):
        await joined.get()


async def test_returning_may_be_none(db: DB) -> None:
    numbers = await _numbers(db)
    assert (await numbers.insert({"id": 9, "a": 1, "b": 1}, returning=None)).rows == ()


async def test_uuid_values_match_text_columns(db: DB) -> None:
    users = db.table("qs_users")
    await users.insert({"id": 50, "name": "u", "org": 1, "key": UUID(_UUID)})
    assert await users.where("key", UUID(_UUID)).where("id", 50).count() == 1
    assert await users.where_in("key", [UUID(_UUID)]).where("id", 50).count() == 1


async def test_unions_of_several_columns_with_limited_arms(db: DB) -> None:
    pairs = (await _numbers(db)).select("id", raw("a as n"))
    last = pairs.order_by("id", "desc").limit(1)
    assert await pairs.where("id", 1).union(last).order_by("id").pluck("id") == [1, 5]
    mixed = pairs.where("id", 1).union_all(last).union(pairs.where("id", 2))
    assert await mixed.count() == 3


async def test_unused_raw_parameters_are_ignored(db: DB) -> None:
    assert await db.scalar("SELECT 1", {"unused": Decimal(1)}) == 1


async def test_rows_without_values_get_the_defaults(db: DB) -> None:
    await Schema(db).create("defaults", lambda t: (t.id(), t.integer("n").default(3)))
    table = db.table("defaults")
    await table.where("n", 1).count()
    assert (await table.insert_many([{}, {}], returning=["n"])).rows == ({"n": 3}, {"n": 3})
    await table.insert({})
    assert await table.pluck("n") == [3, 3, 3]


async def test_aggregates_use_the_table_they_name(db: DB) -> None:
    schema = Schema(db)
    await schema.create("authors", lambda t: (t.id(), t.string("name")))
    await schema.create("posts", lambda t: (t.id(), t.integer("by"), t.string("name")))
    await db.table("authors").insert({"id": 1, "name": "ann"})
    await db.table("posts").insert_many([{"id": i, "by": 1, "name": f"p{i}"} for i in (1, 2, 3)])
    joined = db.table("authors").join("posts", "authors.id", "=", "posts.by")
    both = joined.select("authors.id", "posts.id").distinct()
    assert await both.sum("posts.id") == 6
    assert await both.sum("authors.id") == 3
    assert await joined.group_by("authors.id", "posts.id").sum("posts.id") == 6
    with pytest.raises(ValueError, match=r"posts\.id"):
        await joined.select("authors.id").distinct().sum("posts.id")


async def test_aliases_may_have_capital_letters(db: DB) -> None:
    numbers = await _numbers(db)
    for alias in ("Total", '"Total"'):
        totals = numbers.select("b", raw(f"sum(a) as {alias}")).group_by("b")
        assert [r["b"] for r in await totals.order_by("Total", "desc").get()] == [5, 4, 3, 2, 1]
        assert await totals.order_by("b").pluck("Total") == [1, 2, 3, 4, 5]
        assert await totals.sum("Total") == 15


async def test_union_arms_keep_columns_that_share_a_name(db: DB) -> None:
    schema = Schema(db)
    await schema.create("authors", lambda t: t.id())
    await schema.create("posts", lambda t: (t.id(), t.integer("by")))
    await db.table("authors").insert({"id": 1})
    await db.table("posts").insert({"id": 7, "by": 1})
    joined = db.table("authors").join("posts", "authors.id", "=", "posts.by")
    pairs = joined.select("authors.id", "posts.id")
    rows = await pairs.union_all(pairs.order_by("authors.id").limit(1)).get()
    assert [tuple(row.values()) for row in rows] == [(1, 7), (1, 7)]


async def test_rows_have_the_columns_added_since_the_last_read(db: DB) -> None:
    schema = Schema(db)
    await schema.create("grows", lambda t: t.id())
    await db.table("grows").insert({"id": 1})
    assert await db.table("grows").get() == [{"id": 1}]
    more = db.table("grows").select("grows.*", raw("9 as z"))
    assert await more.get() == [{"id": 1, "z": 9}]
    await schema.alter("grows", lambda t: t.integer("n").default(2))
    assert await db.table("grows").get() == [{"id": 1, "n": 2}]
    assert await more.get() == [{"id": 1, "n": 2, "z": 9}]


async def test_distinct_queries_can_be_ordered_by_a_selected_expression(db: DB) -> None:
    numbers = await _numbers(db)
    twice = raw("a * :k", {"k": 2})
    for selected in (twice, raw("a * :k as v", {"k": 2})):
        rows = await numbers.select(selected).distinct().order_by(twice, "desc").get()
        assert [next(iter(row.values())) for row in rows] == [10, 8, 6, 4, 2]


async def test_raw_sql_refuses_decimals_that_are_not_finite(db: DB) -> None:
    if db.dialect.name == "sqlite":
        with pytest.raises(ValueError, match="non-finite"):
            await db.scalar("SELECT :p", {"p": Decimal("NaN")})
        with pytest.raises(DBError, match="non-finite"):
            await db.table("qs_users").where_raw("id > :p", {"p": Decimal("NaN")}).get()


async def test_order_by_a_selected_expression_after_a_fragment_with_two_columns(db: DB) -> None:
    down = raw("a * -1")
    rows = await (await _numbers(db)).select(raw("a, b"), down).order_by(down).get()
    assert [row["a"] for row in rows] == [5, 4, 3, 2, 1]


async def test_unions_with_every_column_and_limited_arms(db: DB) -> None:
    numbers = await _numbers(db)
    first, second = (numbers.select("numbers.*", raw(f"{k} as k")) for k in (1, 2))
    assert len(await first.union_all(second.order_by("id").limit(1)).get()) == 6
    assert len(await first.union(first).union_all(second).get()) == 10


async def test_aggregates_of_distinct_rows(db: DB) -> None:
    await Schema(db).create("pairs", lambda t: (t.integer("a"), t.integer("b")))
    pairs = db.table("pairs")
    await pairs.insert_many([{"a": 1, "b": 5}, {"a": 2, "b": 5}, {"a": 2, "b": 5}])
    assert await pairs.distinct().count() == 2
    assert await pairs.distinct().count("b") == 1
    assert await pairs.distinct().sum("b") == 5
    assert await pairs.distinct().select("a", "b").sum("b") == 10


async def test_raw_filters_may_end_in_a_comment(db: DB) -> None:
    assert await (await _numbers(db)).where_raw("a = 1 -- first").count() == 1


async def test_unions_leave_plain_arms_as_they_are(db: DB) -> None:
    numbers = await _numbers(db)
    limited = numbers.select("id", "a").limit(1)
    assert len(await numbers.select("id", raw("1")).union_all(limited).get()) == 6


async def test_distinct_rows_ordered_by_an_expression_after_another(db: DB) -> None:
    down = raw("a * :k", {"k": -1})
    query = (await _numbers(db)).select(raw("a * 2 as n"), down).distinct().order_by(down)
    assert [row["n"] for row in await query.get()] == [10, 8, 6, 4, 2]


async def test_aggregates_of_distinct_groups_and_unions(db: DB) -> None:
    numbers = await _numbers(db)
    with pytest.raises(ValueError, match="Select 'b'"):
        await numbers.group_by("a").distinct().sum("b")
    assert await numbers.distinct().union_all(numbers).sum("a") == 30


async def test_locked_union_arms(db: DB) -> None:
    ids = (await _numbers(db)).select("id")
    assert len(await ids.union_all(ids.lock_for_update()).get()) == 10


async def test_uuids_in_raw_filters_and_json(db: DB) -> None:
    await Schema(db).create("keys", lambda t: (t.uuid("id").primary(), t.json("data")))
    key, keys = UUID(int=7), db.table("keys")
    await keys.insert({"id": key, "data": JSON({"key": str(key)})})
    assert await keys.where_raw("id = :id", {"id": key}).count() == 1
    assert await keys.where_json("data", "key", key).count() == 1
