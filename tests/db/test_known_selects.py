"""A query that reuses a statement sends the same SQL and values as one that builds its own."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import StatementError

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, QueryEvent, open_db, raw
from karu.db import _known_selects as known_selects
from karu.db.query import Query
from karu.schema import Schema


@pytest.fixture
async def shop(db_url: str) -> AsyncIterator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(handle).create(
            "known_items",
            lambda t: (
                t.id(),
                t.string("label", 50).nullable(),
                t.integer("stock"),
                t.integer("param").default(1),
                t.decimal("price", 8, 2),
                t.boolean("active"),
                t.timestamp_tz("made_at"),
            ),
        )
        await Schema(handle).create(
            "known_tags",
            lambda t: (
                t.id(),
                t.integer("item_id"),
                t.string("tag", 50),
                t.integer("param").default(2),
            ),
        )
        for n in range(1, 6):
            await handle.table("known_items").insert(
                {
                    "label": None if n == 5 else f"item {n}",
                    "stock": n % 3,
                    "price": Decimal(n) / 4,
                    "active": n % 2 == 0,
                    "made_at": datetime(2026, 1, n, tzinfo=UTC),
                }
            )
            await handle.table("known_tags").insert({"item_id": n, "tag": f"tag {n % 2}"})
        yield handle
    finally:
        await handle.close()


type Build = Callable[[Query, int], Query]

REUSED: dict[str, Build] = {
    "all": lambda q, n: q,
    "id": lambda q, n: q.where("id", n),
    "and, or": lambda q, n: q.where("stock", ">=", n - 1).or_where("label", f"item {n}"),
    "like": lambda q, n: q.where("label", "like", f"%{n}"),
    "bool": lambda q, n: q.where("active", n == 1),
    "decimal": lambda q, n: q.where("price", "<", Decimal(n)),
    "date": lambda q, n: q.where("made_at", ">", datetime(2026, 1, n, tzinfo=UTC)),
    "null": lambda q, n: q.where_null("label").or_where("id", n),
    "page": lambda q, n: q.where("id", ">", n).order_by("id", "desc").limit(n).offset(n - 1),
    "limit": lambda q, n: q.where("stock", "<", 3).order_by("id").limit(n),
    "columns": lambda q, n: q.select("stock", "active").distinct().where("stock", n),
    "groups": lambda q, n: q.select("stock").where("id", ">", n).group_by("stock"),
    "join": lambda q, n: (
        q.join("known_tags", "known_items.id", "=", "known_tags.item_id")
        .select("known_items.id", "known_tags.tag")
        .where("known_tags.tag", f"tag {n % 2}")
    ),
    "lock": lambda q, n: q.where("id", n).lock_for_update(),
}
BUILT: dict[str, Build] = {
    "offset": lambda q, n: q.order_by("id").offset(n),
    "columns named like a placeholder": lambda q, n: (
        q.join("known_tags", "known_items.id", "=", "known_tags.item_id")
        .select("known_items.param", "known_tags.param")
        .where("known_items.id", n)
        .limit(1)
    ),
    "is null": lambda q, n: q.where("label", None),
    "raw": lambda q, n: q.where(raw("stock = :n", {"n": n})),
    "raw column": lambda q, n: q.select("id", raw("stock * 2 as twice")).where("id", n),
    "in": lambda q, n: q.where_in("id", [n, n + 1]),
    "sql expression": lambda q, n: q.where("id", sa.literal(n) + 1),
}


async def _run(handle: DB, build: Build, n: int) -> tuple[list[Any], list[Any]]:
    sent: list[Any] = []

    def note(_c: Any, _cur: Any, sql: str, params: Any, _ctx: Any, _many: bool) -> None:
        sent.append((sql, params))

    engine = handle.primary_engine.sync_engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        rows = await build(handle.table("known_items"), n).get()
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return rows, sent


@pytest.mark.parametrize("name", [*REUSED, *BUILT])
async def test_same_sql_values_and_rows(
    shop: DB, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    build = (REUSED | BUILT)[name]
    events: list[QueryEvent] = []
    shop.on_query(events.append)
    reused = [await _run(shop, build, n) for n in (1, 2, 1)]
    expected_cached = name in REUSED or (name == "in" and shop.dialect.name == "postgresql")
    assert len(shop.registry.selects) == expected_cached

    monkeypatch.setattr(known_selects, "_shape", lambda query: None)
    assert reused == [await _run(shop, build, n) for n in (1, 2, 1)]
    seen = [(e.sql, e.params) for e in events]
    assert seen[:3] == seen[3:]


async def test_known_statements_are_limited(shop: DB, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(known_selects, "_MAX_KNOWN", 3)
    columns = ("id", "stock", "price", "active", "label")
    for column in columns:
        assert len(await shop.table("known_items").select(column).get()) == 5
        assert len(shop.registry.selects) <= 3


async def test_a_wrong_limit_is_refused_as_before(shop: DB) -> None:
    query: Any = shop.table("known_items")
    with pytest.raises(ValueError):
        await query.limit("many").get()


async def test_a_known_statement_needs_its_values(shop: DB) -> None:
    query = shop.table("known_items").where("id", 1).limit(1)
    stmt, _ = known_selects.select_and_values(query)
    async with shop.primary_engine.connect() as conn:
        with pytest.raises(StatementError, match="A value is required"):
            await conn.execute(stmt)
