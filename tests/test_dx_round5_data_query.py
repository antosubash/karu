"""Round-5 DX regressions: where_in subqueries, time columns, paginator JSON payloads."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import time
from typing import Annotated

import pytest

from karu import json as kjson
from karu import model
from karu._internal.json import SecretStr
from karu.config import DatabaseConfig
from karu.db import DB, open_db
from karu.pagination import CursorPaginator, Paginator, SimplePaginator
from karu.schema import Blueprint, Schema


@model.dataclass(kw_only=True, table="r5_slots")
class _Slot(model.Model):
    id: Annotated[int | None, model.pk()] = None
    owner_id: int
    starts: time


@model.dataclass(kw_only=True, table="r5_owners")
class _Owner(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str


def _urls() -> list[str]:
    urls = ["sqlite+aiosqlite:///:memory:"]
    if os.environ.get("KARU_TEST_POSTGRES_URL"):
        urls.append(os.environ["KARU_TEST_POSTGRES_URL"])
    return urls


@pytest.fixture(params=_urls(), ids=lambda u: u.split(":", 1)[0])
async def db(request: pytest.FixtureRequest) -> AsyncIterator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr(request.param)))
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
    created = await model.create(_Slot, {"owner_id": 2, "starts": time(14, 5)}, db=db)
    rows = await db.table("r5_slots").order_by("id").get()
    assert [r["starts"] for r in rows] == [time(9, 30), time(14, 5)]
    fresh = await model.find_or_fail(_Slot, model.key(created), db=db)
    assert fresh.starts == time(14, 5)
    early = await db.table("r5_slots").where("starts", "<", time(12, 0)).pluck("owner_id")
    assert early == [1]


async def test_where_in_accepts_query_and_model_query_subqueries(db: DB) -> None:
    for name in ("ann", "bob", "cy"):
        await db.table("r5_owners").insert({"name": name})
    for owner_id in (1, 3, 3):
        await db.table("r5_slots").insert({"owner_id": owner_id, "starts": time(8, 0)})
    sub = db.table("r5_slots").select("owner_id")
    names = await db.table("r5_owners").where_in("id", sub).order_by("id").pluck("name")
    assert names == ["ann", "cy"]
    assert await db.table("r5_owners").where_not_in("id", sub).pluck("name") == ["bob"]
    owners = model.query(_Owner, db=db).where("name", "!=", "cy")
    slot_ids = await model.query(_Slot, db=db).where_in("owner_id", owners).pluck("id")
    assert slot_ids == [1]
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
