"""Reusable schema, dump/reload, migration, and Postgres concurrent-index contracts."""

from __future__ import annotations

from karu.dates import now
from karu.db import DB, DBError, DialectCapabilityError
from karu.migrate import Migration, Migrator
from karu.schema import Schema, dump_schema, load_schema_dump
from karu.testing.contracts._helpers import require_capability

__all__ = ["contract_postgres_concurrent_index", "contract_schema_and_migrations"]


async def contract_schema_and_migrations(db: DB) -> None:
    """Verify Schema DDL/alter/introspection, dump/load round-trip, and Migrator lifecycle."""
    schema = Schema(db)
    await schema.drop_all_tables()

    await schema.create(
        "contract_parents",
        lambda t: (
            t.id(),
            t.string("slug", 100).unique(),
            t.boolean("active").default(True),
            t.timestamps_tz(),
        ),
    )
    await schema.create(
        "contract_children",
        lambda t: (
            t.id(),
            t.foreign_id("parent_id").constrained("contract_parents", on_delete="CASCADE"),
            t.string("label", 100),
            t.integer("rank").default(1),
            t.check("rank >= 0", name="ck_contract_children_rank"),
            t.index(("parent_id", "rank"), name="idx_cc_parent_rank"),
            t.index(("label",), name="idx_cc_active_label", where="rank > 0"),
        ),
    )

    require_capability(
        await schema.has_table("contract_parents"), "has_table(contract_parents) failed"
    )
    require_capability(
        await schema.has_column("contract_children", "label"), "has_column(label) failed"
    )
    fks = await schema.foreign_keys("contract_children")
    require_capability(
        any(fk.get("referred_table") == "contract_parents" for fk in fks), f"missing FK: {fks}"
    )
    idxs = await schema.indexes("contract_children")
    idx_names = {i.get("name") for i in idxs}
    require_capability("idx_cc_parent_rank" in idx_names, f"missing index in {idx_names}")
    require_capability("idx_cc_active_label" in idx_names, f"missing partial index in {idx_names}")

    # Alter: add, rename, change, drop column
    await schema.alter(
        "contract_children",
        lambda t: (
            t.string("temp_col", 40).nullable(),
            t.rename_column("label", "title"),
        ),
    )
    require_capability(
        await schema.has_column("contract_children", "title"), "rename_column failed"
    )
    require_capability(
        await schema.has_column("contract_children", "temp_col"), "add column failed"
    )

    parents = db.table("contract_parents")
    stamps = {"created_at": now(), "updated_at": now()}
    await parents.insert_many([{"slug": slug, **stamps} for slug in ("first", "last")])
    await parents.where("slug", "last").delete()
    await schema.alter("contract_parents", lambda t: t.text("slug").change())
    await parents.insert({"slug": "next", **stamps})
    ids = await parents.order_by("id").pluck("id")
    require_capability(ids == [1, 3], f"id() must not give a deleted row's id again, got {ids}")

    await schema.alter(
        "contract_children",
        lambda t: (
            t.string("title", 180).nullable().change(),
            t.drop_column("temp_col"),
        ),
    )
    require_capability(
        not await schema.has_column("contract_children", "temp_col"), "drop_column failed"
    )

    too_long = False
    try:
        await db.table("contract_children").insert({"parent_id": 3, "title": "x" * 181})
    except DBError:
        too_long = True
    require_capability(too_long, "a text longer than its column must be refused")

    # Dump & reload round-trip
    ddl = await dump_schema(db)
    require_capability(
        "contract_parents" in ddl and "contract_children" in ddl, "dump_schema missing tables"
    )
    await schema.drop_all_tables()
    require_capability(await schema.tables() == [], "drop_all_tables left tables behind")
    await load_schema_dump(db, ddl)
    reloaded = await schema.tables()
    require_capability(
        "contract_parents" in reloaded and "contract_children" in reloaded,
        f"load_schema_dump failed: {reloaded}",
    )

    # Migrator lifecycle: status, run, idempotency, no_transaction, fresh
    await schema.drop_all_tables()

    async def _m1(s: Schema) -> None:
        await s.create("mig_a", lambda t: (t.id(), t.string("name", 80)))

    async def _m2(s: Schema) -> None:
        await s.create("mig_b", lambda t: (t.id(), t.string("tag", 40)))

    migs = (
        Migration(name="m001_create_mig_a", up=_m1),
        Migration(name="m002_create_mig_b", up=_m2, no_transaction=True),
    )
    migrator = Migrator(db, migs)
    pending = await migrator.status()
    require_capability(
        [p.ran for p in pending] == [False, False], f"expected pending status: {pending}"
    )

    ran = await migrator.run()
    require_capability(
        ran == ["m001_create_mig_a", "m002_create_mig_b"], f"unexpected ran list: {ran}"
    )
    require_capability(await migrator.run() == [], "second migrate run must be idempotent")
    done = await migrator.status()
    require_capability(
        all(s.ran and s.batch == 1 and s.ran_at is not None for s in done), f"bad status: {done}"
    )

    fresh_ran = await migrator.fresh()
    require_capability(
        fresh_ran == ["m001_create_mig_a", "m002_create_mig_b"], f"fresh failed: {fresh_ran}"
    )


async def contract_postgres_concurrent_index(db: DB) -> None:
    """Verify PostgreSQL online=True concurrent index enforces NoTransaction."""
    schema = Schema(db)
    await schema.drop_if_exists("contract_concurrent")
    await schema.create("contract_concurrent", lambda t: (t.id(), t.string("code", 64)))

    raised = False
    try:
        async with db.transaction():
            await schema.alter(
                "contract_concurrent",
                lambda t: t.index(("code",), name="idx_conc_code", online=True),
            )
    except DialectCapabilityError:
        raised = True
    require_capability(
        raised, "expected DialectCapabilityError for online=True index inside transaction"
    )

    await schema.alter(
        "contract_concurrent",
        lambda t: t.index(("code",), name="idx_conc_code", online=True),
    )
    idx_names = {i.get("name") for i in await schema.indexes("contract_concurrent")}
    require_capability("idx_conc_code" in idx_names, f"concurrent index missing: {idx_names}")
