"""Reusable CRUD and query-builder database contract assertions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from karu.db import DB, JSON, UniqueViolationError, raw
from karu.schema import Schema
from karu.testing.contracts._helpers import require_capability

__all__ = ["contract_crud_and_query_builder"]


async def contract_crud_and_query_builder(db: DB) -> None:
    """Verify CRUD, immutable cloning, filters, joins, unions, aggregates, cursor, and upsert."""
    schema = Schema(db)
    await schema.drop_if_exists("contract_items")
    await schema.drop_if_exists("contract_orgs")
    await schema.create(
        "contract_orgs",
        lambda t: (t.id(), t.string("slug", 100).unique(), t.string("name", 120)),
    )
    await schema.create(
        "contract_items",
        lambda t: (
            t.id(),
            t.foreign_id("org_id").references("contract_orgs", "id", on_delete="CASCADE"),
            t.string("code", 64).unique(),
            t.string("title", 200),
            t.integer("score").default(0),
            t.string("note", 200).nullable(),
            t.jsonb("meta").nullable(),
            t.timestamp_tz("created_at").nullable(),
        ),
    )

    org_a = await db.table("contract_orgs").insert(
        {"slug": "acme", "name": "Acme"}, returning=("id",)
    )
    org_b = await db.table("contract_orgs").insert(
        {"slug": "beta", "name": "Beta"}, returning=("id",)
    )
    org_a_id, org_b_id = org_a.rows[0]["id"], org_b.rows[0]["id"]

    t1_raw = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    t2_raw = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    t1: Any = t1_raw.isoformat() if db.dialect.name == "sqlite" else t1_raw
    t2: Any = t2_raw.isoformat() if db.dialect.name == "sqlite" else t2_raw
    await db.table("contract_items").insert_many(
        [
            {
                "org_id": org_a_id,
                "code": "k1",
                "title": "Alpha 100% real_deal",
                "score": 10,
                "note": "present",
                "meta": JSON({"tier": "pro", "active": True}),
                "created_at": t1,
            },
            {
                "org_id": org_a_id,
                "code": "k2",
                "title": "Alpha plain",
                "score": 20,
                "note": None,
                "meta": JSON({"tier": "free", "active": False}),
                "created_at": t2,
            },
            {
                "org_id": org_b_id,
                "code": "k3",
                "title": "Gamma item",
                "score": 30,
                "note": "other",
                "meta": JSON({"tier": "pro", "active": True}),
                "created_at": t2,
            },
        ]
    )

    # Immutable cloning
    base_q = db.table("contract_items")
    q_filtered = base_q.where("code", "k1")
    require_capability(
        len(await base_q.get()) == 3, "base Query must remain unmodified after chaining"
    )
    require_capability(len(await q_filtered.get()) == 1, "filtered Query must match k1")

    # Single-row helpers & where variants
    sole = await q_filtered.sole()
    require_capability(sole["title"] == "Alpha 100% real_deal", "sole() mismatch")
    require_capability(await q_filtered.value("score") == 10, "value() mismatch")
    require_capability(
        await base_q.order_by("code").pluck("code") == ["k1", "k2", "k3"], "pluck() mismatch"
    )
    require_capability(
        await base_q.where("code", "missing").exists() is False, "exists() should be False"
    )
    require_capability(
        len(await base_q.where("code", "k1").or_where("code", "k3").get()) == 2,
        "or_where() mismatch",
    )
    require_capability(
        len(await base_q.where_eq_if("code", None).get()) == 3, "where_eq_if(None) failed"
    )
    require_capability(
        len(await base_q.when(True, lambda q: q.where("score", ">", 15)).get()) == 2, "when()"
    )

    # LIKE wildcard escaping in where_contains
    pct_rows = await base_q.where_contains("title", "100% real_deal").get()
    require_capability(
        [r["code"] for r in pct_rows] == ["k1"], "where_contains() wildcard escape failed"
    )
    underscore_miss = await base_q.where_contains("title", "realXdeal").get()
    require_capability(
        underscore_miss == [], "underscore must be escaped literally in where_contains()"
    )

    # where_in with 650 items (exercises SQLite 500-chunking and Postgres = ANY)
    big_codes = [f"miss_{i}" for i in range(648)] + ["k1", "k3"]
    big_rows = await base_q.where_in("code", big_codes).order_by("code").get()
    require_capability([r["code"] for r in big_rows] == ["k1", "k3"], "650-item where_in() failed")
    not_in_rows = await base_q.where_not_in("code", ["k1", "k3"]).get()
    require_capability([r["code"] for r in not_in_rows] == ["k2"], "where_not_in() failed")

    # null / between / exists / json / date
    require_capability(len(await base_q.where_null("note").get()) == 1, "where_null() failed")
    require_capability(
        len(await base_q.where_not_null("note").get()) == 2, "where_not_null() failed"
    )
    require_capability(
        len(await base_q.where_between("score", 10, 20).get()) == 2, "where_between() failed"
    )
    sub_match = (
        db.table("contract_orgs")
        .select("id")
        .where_raw(
            "contract_orgs.id = contract_items.org_id AND contract_orgs.slug = :slug",
            {"slug": "beta"},
        )
    )
    require_capability(
        [r["code"] for r in await base_q.where_exists(sub_match).get()] == ["k3"],
        "where_exists() failed",
    )
    json_rows = await base_q.where_json("meta", "tier", "pro").order_by("code").get()
    require_capability([r["code"] for r in json_rows] == ["k1", "k3"], "where_json() failed")
    date_rows = await base_q.where_date("created_at", "2026-03-01").get()
    require_capability([r["code"] for r in date_rows] == ["k1"], "where_date() failed")

    # joins, unions, ordering, limit/without_limit, group_by/having
    joined = (
        await db.table("contract_items")
        .select("contract_items.code", "contract_orgs.slug")
        .join("contract_orgs", "org_id", "=", "id")
        .order_by("contract_items.code")
        .get()
    )
    require_capability(joined[0] == {"code": "k1", "slug": "acme"}, f"join() mismatch: {joined[0]}")
    left_joined = (
        await db.table("contract_orgs")
        .select("contract_orgs.slug")
        .left_join("contract_items", "id", "=", "org_id")
        .distinct()
        .order_by("contract_orgs.slug")
        .get()
    )
    require_capability(len(left_joined) == 2, "left_join() mismatch")

    u_rows = (
        await db.table("contract_items")
        .select("code")
        .where("code", "k1")
        .union(db.table("contract_items").select("code").where("code", "k3"))
        .get()
    )
    require_capability(sorted(r["code"] for r in u_rows) == ["k1", "k3"], "union() mismatch")
    require_capability((await base_q.latest().first()) is not None, "latest() failed")
    require_capability((await base_q.oldest().first()) is not None, "oldest() failed")
    require_capability(len(await base_q.limit(1).offset(1).get()) == 1, "limit/offset failed")
    require_capability(
        len(await base_q.limit(1).without_limit().get()) == 3, "without_limit() failed"
    )

    grouped = (
        await db.table("contract_items")
        .select("org_id", raw("SUM(score) AS total_score"))
        .group_by("org_id")
        .having("org_id", "=", org_a_id)
        .get()
    )
    require_capability(
        len(grouped) == 1 and int(grouped[0]["total_score"]) == 30, "group_by/having failed"
    )

    # Aggregates
    require_capability(await base_q.count() == 3, "count() failed")
    require_capability(int(await base_q.sum("score")) == 60, "sum() failed")
    require_capability(float(await base_q.avg("score")) == 20.0, "avg() failed")
    require_capability(await base_q.min("score") == 10, "min() failed")
    require_capability(await base_q.max("score") == 30, "max() failed")

    # Chunk & streaming cursor
    chunked: list[str] = []
    await base_q.order_by("code").chunk(2, lambda batch: chunked.extend(r["code"] for r in batch))
    require_capability(chunked == ["k1", "k2", "k3"], f"chunk() mismatch: {chunked}")

    streamed: list[str] = []
    async with base_q.order_by("code").cursor() as rows_it:
        async for row in rows_it:
            streamed.append(row["code"])
    require_capability(streamed == ["k1", "k2", "k3"], f"cursor() mismatch: {streamed}")

    # Upsert, increment, decrement, update, delete, UniqueViolationError
    await base_q.upsert(
        [
            {"org_id": org_a_id, "code": "k1", "title": "Alpha updated", "score": 99},
            {"org_id": org_b_id, "code": "k4", "title": "Delta", "score": 40},
        ],
        conflict_cols=("code",),
        update_cols=("title", "score"),
    )
    require_capability(
        await base_q.where("code", "k1").value("score") == 99, "upsert update failed"
    )
    require_capability(await base_q.count() == 4, "upsert insert failed")
    await base_q.where("code", "k4").increment("score", 5)
    require_capability(await base_q.where("code", "k4").value("score") == 45, "increment failed")
    await base_q.where("code", "k4").decrement("score", 15)
    require_capability(await base_q.where("code", "k4").value("score") == 30, "decrement failed")
    await base_q.where("code", "k4").update({"title": "Delta 2"})
    require_capability(
        await base_q.where("code", "k4").value("title") == "Delta 2", "update failed"
    )
    deleted = await base_q.where("code", "k4").delete()
    require_capability(deleted == 1, "delete failed")

    raised_unique = False
    try:
        await base_q.insert({"org_id": org_a_id, "code": "k1", "title": "dup", "score": 0})
    except UniqueViolationError:
        raised_unique = True
    require_capability(raised_unique, "expected UniqueViolationError on duplicate unique code")

    # Ensure mypy/ty sees Any cleanly
    _verify: Any = await db.select_one(
        "SELECT code FROM contract_items WHERE code = :c", {"c": "k1"}
    )
    require_capability(_verify["code"] == "k1", "select_one failed")
