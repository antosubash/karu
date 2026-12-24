"""Round-5 DX regressions: where_in subqueries, time columns, paginator JSON payloads."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import time

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import jsonlib as kjson
from karu import orm
from karu._internal.json import SecretStr
from karu.config import DatabaseConfig
from karu.db import DB, open_db
from karu.pagination import CursorPaginator, Paginator, SimplePaginator
from karu.schema import Blueprint, Schema
from karu.testing.services import require_postgres


class _Base(orm.Model, DeclarativeBase):
    pass


class _Slot(_Base):
    __tablename__ = "r5_slots"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    owner_id: Mapped[int]
    starts: Mapped[time]


@pytest.fixture(params=["sqlite", "postgres"])
async def db(request: pytest.FixtureRequest) -> AsyncIterator[DB]:
    url = "sqlite+aiosqlite:///:memory:" if request.param == "sqlite" else require_postgres()
    database = open_db(DatabaseConfig(url=SecretStr(url)))
    s = Schema(database)
    await s.drop_if_exists("r5_slots")
    await s.drop_if_exists("r5_owners")

    def slots(t: Blueprint) -> None:
        t.id()
        t.integer("owner_id")
        t.time("starts")

    await s.create("r5_owners", lambda t: (t.id(), t.string("name", 20)))
    await s.create("r5_slots", slots)
    try:
        yield database
    finally:
        await s.drop_if_exists("r5_slots")
        await s.drop_if_exists("r5_owners")
        await database.close()


async def test_time_column_round_trips_through_builder_and_models(db: DB) -> None:
    await db.table("r5_slots").insert({"owner_id": 1, "starts": time(9, 30)})
    async with db.session() as session:
        session.add(created := _Slot(owner_id=2, starts=time(14, 5)))
    rows = await db.table("r5_slots").order_by("id").get()
    assert [r["starts"] for r in rows] == [time(9, 30), time(14, 5)]
    async with db.session(read_only=True) as session:
        fresh = await session.get_one(_Slot, created.id)
    assert fresh.starts == time(14, 5)
    early = await db.table("r5_slots").where("starts", "<", time(12, 0)).pluck("owner_id")
    assert early == [1]


async def test_where_in_accepts_query_subqueries(db: DB) -> None:
    for name in ("ann", "bob", "cy"):
        await db.table("r5_owners").insert({"name": name})
    for owner_id in (1, 3, 3):
        await db.table("r5_slots").insert({"owner_id": owner_id, "starts": time(8, 0)})
    sub = db.table("r5_slots").select("owner_id")
    names = await db.table("r5_owners").where_in("id", sub).order_by("id").pluck("name")
    assert names == ["ann", "cy"]
    assert await db.table("r5_owners").where_not_in("id", sub).pluck("name") == ["bob"]
    with pytest.raises(ValueError, match="exactly one column"):
        db.table("r5_owners").where_in("id", db.table("r5_slots"))


def test_paginator_json_payloads_include_page_metadata() -> None:
    page = Paginator(items=[{"id": 4}, {"id": 5}], total=5, per_page=3, current_page=2)
    assert kjson.loads(kjson.dumps(page)) == {
        "items": [{"id": 4}, {"id": 5}],
        "total": 5,
        "per_page": 3,
        "current_page": 2,
        "last_page": 2,
        "from": 4,
        "to": 5,
        "next_page": None,
        "previous_page": 1,
        "has_more_pages": False,
    }
    simple = SimplePaginator(items=[1], per_page=1, current_page=1, has_more=True)
    assert kjson.loads(kjson.dumps(simple))["next_page"] == 2
    cursor = CursorPaginator(
        items=[1], per_page=1, next_cursor="n", prev_cursor=None, has_more=True
    )
    assert kjson.loads(kjson.dumps(cursor)) == cursor.to_dict()
    assert kjson.loads(kjson.dumps({"page": page}))["page"]["last_page"] == 2
