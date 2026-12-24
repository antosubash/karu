"""Schema changes keep rows, constraints, indexes and triggers, and dumps reload them."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import sqlite3
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiosqlite
import pytest

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import (
    DB,
    DBError,
    DialectCapabilityError,
    ForeignKeyViolationError,
    UniqueViolationError,
    open_db,
)
from karu.factory import Factory
from karu.factory.factory import _infer_fk
from karu.migrate import Migration, Migrator
from karu.schema import Blueprint, Schema, dump_schema, load_schema_dump
from karu.testing.services import require_postgres


def _open(url: str) -> DB:
    return open_db(DatabaseConfig(url=SecretStr(url)))


@pytest.fixture
async def sqlite_db(tmp_path: Path) -> AsyncGenerator[DB]:
    db = _open(f"sqlite:///{tmp_path / 's.db'}")
    try:
        yield db
    finally:
        await db.close()


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    database = _open(db_url)
    try:
        yield database
    finally:
        await database.close()


async def _autocommit(db: DB, sql: str) -> None:
    async with db.primary_engine.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await autocommit.exec_driver_sql(sql)


async def _parent_and_child(s: Schema) -> None:
    await s.create("teams", lambda t: (t.id(), t.string("name")))
    await s.create(
        "members",
        lambda t: (t.id(), t.foreign_id("team_id").constrained(on_delete="cascade")),
    )
    await s.db.table("teams").insert({"id": 1, "name": "a"})
    await s.db.table("members").insert_many([{"id": 1, "team_id": 1}, {"id": 2, "team_id": 1}])


async def test_adding_columns_in_a_transaction_keeps_child_rows(db: DB) -> None:
    s = Schema(db)
    await _parent_and_child(s)
    async with db.transaction():
        await s.alter(
            "teams",
            lambda t: (
                t.integer("size").default(10),
                t.boolean("open").default(True),
                t.string("label").default("it's :new"),
                t.integer("double").nullable().generated_as("id * 2", stored=False)
                if db.dialect.name == "sqlite"
                else t.integer("double").nullable().generated_as("id * 2"),
            ),
        )
        await s.alter("teams", lambda t: t.rename_column("name", "title"))
    row = await db.table("teams").sole()
    assert (row["size"], bool(row["open"]), row["label"]) == (10, True, "it's :new")
    assert (row["double"], row["title"]) == (2, "a")
    assert await db.table("members").count() == 2


async def test_rebuilding_a_referenced_table_in_a_transaction_is_refused(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)
    async with sqlite_db.transaction():
        for change in (
            lambda t: t.integer("n").nullable().generated_as("id * 2"),
            lambda t: t.primary("id", "name"),
            lambda t: t.drop_column("name"),
            lambda t: t.foreign("id", "teams", on_delete="cascade"),
        ):
            with pytest.raises(DialectCapabilityError, match="Cannot safely rebuild"):
                await s.alter("teams", change)
    assert await sqlite_db.table("members").count() == 2


async def test_foreign_key_columns_can_be_added_and_dropped(db: DB) -> None:
    s = Schema(db)
    await _parent_and_child(s)
    await s.alter("members", lambda t: t.foreign_id("backup_id").nullable().constrained("teams"))
    with pytest.raises(ForeignKeyViolationError):
        await db.table("members").insert({"id": 3, "team_id": 1, "backup_id": 99})
    await s.alter(
        "members",
        lambda t: (t.drop_foreign("fk_members_backup_id"), t.drop_foreign("fk_members_team_id")),
    )
    await db.table("members").insert({"id": 3, "team_id": 98, "backup_id": 99})
    await db.table("members").where("team_id", 98).delete()
    await s.alter(
        "members", lambda t: t.foreign_id("team_id").constrained(on_delete="cascade").change()
    )
    assert [fk["referred_table"] for fk in await s.foreign_keys("members")] == ["teams"]


async def test_rebuild_keeps_what_reflection_leaves_out(sqlite_db: DB) -> None:
    db, s = sqlite_db, Schema(sqlite_db)
    await s.create("log", lambda t: (t.id(), t.string("note")))
    await s.create(
        "notes",
        lambda t: (
            t.id(),
            t.string("body"),
            t.integer("n").default(1),
            t.integer("twice").nullable().generated_as("n * 2"),
            t.string("tag").default("a:b :new"),
            t.string("extra").nullable().index(),
            t.check("n < 100"),
            t.check("body <> ':none'", name="ck_body"),
            t.index("n", where="body <> ':x'"),
        ),
    )
    await db.exec("CREATE UNIQUE INDEX notes_lower ON notes (lower(body))")
    await db.exec(
        "CREATE TRIGGER notes_ai AFTER INSERT ON notes "
        "BEGIN INSERT INTO log (note) VALUES (new.body); SELECT 1; END"
    )
    await db.exec("CREATE VIEW short_notes AS SELECT id, body FROM notes")
    await db.table("notes").insert({"body": "One", "n": 4})

    await s.alter("notes", lambda t: (t.string("body", 60).change(), t.unique("n")))
    await s.alter("notes", lambda t: t.drop_column("extra"))

    await db.table("notes").insert({"body": "Two", "n": 5})
    assert await db.table("notes").order_by("id").pluck("twice") == [8, 10]
    assert await db.table("notes").pluck("tag") == ["a:b :new"] * 2
    assert await db.table("log").pluck("note") == ["One", "Two"]
    assert len(await db.select("SELECT * FROM short_notes")) == 2
    with pytest.raises(UniqueViolationError):
        await db.table("notes").insert({"body": "ONE", "n": 6})
    for bad in ({"body": "big", "n": 100}, {"body": ":none", "n": 7}):
        with pytest.raises(DBError, match="CHECK constraint failed"):
            await db.table("notes").insert(bad)
    rows = await db.select("SELECT name, sql FROM sqlite_master WHERE type = 'index'")
    indexes = {row["name"]: row["sql"] for row in rows}
    assert "notes_lower" in indexes
    assert "body <> ':x'" in indexes["idx_notes_n"]
    assert "idx_notes_extra" not in indexes
    assert await db.scalar("PRAGMA legacy_alter_table") == 0


async def test_alter_adds_primary_keys_and_several_unnamed_checks(db: DB) -> None:
    s = Schema(db)
    await s.create("pairs", lambda t: (t.integer("a"), t.integer("b")))
    await s.alter("pairs", lambda t: t.primary("a", "b"))
    await s.alter("pairs", lambda t: (t.check("a > 0"), t.check("b > 0")))
    await s.alter("pairs", lambda t: (t.string("c"), t.unique("c")))
    row = {"a": 1, "b": 1, "c": "x"}
    await db.table("pairs").insert(row)
    with pytest.raises(UniqueViolationError):
        await db.table("pairs").insert({**row, "c": "y"})
    for col in ("a", "b"):
        with pytest.raises(DBError, match=r"(?i)check constraint"):
            await db.table("pairs").insert({**row, col: 0, "c": "z"})


async def test_dropping_a_column_drops_what_depends_on_it(db: DB) -> None:
    s = Schema(db)
    await s.create(
        "p",
        lambda t: (
            t.id(),
            t.string("n"),
            t.integer("m").default(1),
            t.check("n <> 'm'"),
            t.check("length(n) > 0", name="ck_n"),
            t.check("m > 0"),
            t.index("m", where="n <> 'x'"),
            t.index("m", name="keep_m"),
        ),
    )
    await db.exec("CREATE INDEX lower_n ON p (lower(n))")
    await s.alter("p", lambda t: t.drop_column("n"))
    assert [i["name"] for i in await s.indexes("p")] == ["keep_m"]
    with pytest.raises(DBError, match=r"(?i)check constraint"):
        await db.table("p").insert({"m": 0})


async def test_a_failed_alter_leaves_the_table_as_it_was(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("p", lambda t: (t.id(), t.integer("n").index()))
    await sqlite_db.table("p").insert_many([{"n": 1}, {"n": 1}])
    async with sqlite_db.transaction():
        with pytest.raises(UniqueViolationError):
            await s.alter("p", lambda t: t.unique("n"))
    with pytest.raises(UniqueViolationError):
        await s.alter("p", lambda t: t.unique("n"))
    assert [i["name"] for i in await s.indexes("p")] == ["idx_p_n"]
    assert await sqlite_db.table("p").count() == 2


async def test_long_and_repeated_foreign_keys(db: DB) -> None:
    s = Schema(db)
    table, col = "organization_subscription_invoices", "organization_subscription_id"
    await s.create("u", lambda t: t.id())
    await s.create(table, lambda t: (t.id(), t.foreign_id(col).constrained("u")))
    await s.alter(
        table,
        lambda t: t.foreign_id(col).nullable().constrained("u", on_delete="cascade").change(),
    )
    keys = await s.foreign_keys(table)
    assert [fk["options"].get("ondelete") for fk in keys] == ["CASCADE"]
    await s.alter(table, lambda t: t.drop_foreign(f"fk_{table}_{col}"))
    assert await s.foreign_keys(table) == []


async def test_enum_defaults(db: DB) -> None:
    class Status(IntEnum):
        NEW = 1

    await Schema(db).create("p", lambda t: (t.id(), t.integer("n").default(Status.NEW)))
    await db.table("p").insert({"id": 1})
    assert await db.table("p").value("n") == 1


async def test_changing_a_generated_column(db: DB) -> None:
    s = Schema(db)
    await s.create(
        "p", lambda t: (t.id(), t.integer("m"), t.integer("g").nullable().generated_as("m * 2"))
    )
    await db.table("p").insert({"id": 1, "m": 2})

    def change(t: Blueprint) -> None:
        t.integer("g").nullable().generated_as("m * 3").change()

    if db.dialect.name == "postgresql":
        with pytest.raises(DialectCapabilityError, match="drop the column"):
            await s.alter("p", change)
        return
    await s.alter("p", change)
    assert await db.table("p").value("g") == 6


async def test_rebuild_keeps_autoincrement_and_refuses_collations(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await sqlite_db.exec("CREATE TABLE a (id INTEGER PRIMARY KEY AUTOINCREMENT, c TEXT)")
    await s.alter("a", lambda t: t.drop_column("c"))
    sql = await sqlite_db.scalar("SELECT sql FROM sqlite_master WHERE name = 'a'")
    assert "AUTOINCREMENT" in sql
    await sqlite_db.exec("CREATE TABLE b (id INTEGER, email TEXT COLLATE NOCASE UNIQUE, c TEXT)")
    with pytest.raises(DialectCapabilityError, match="COLLATE"):
        await s.alter("b", lambda t: t.drop_column("c"))


async def test_inferred_names_follow_plural_rules(db: DB) -> None:
    s = Schema(db)
    await s.create("categories", lambda t: (t.id(), t.string("name")))
    await s.create("items", lambda t: (t.id(), t.foreign_id("category_id").constrained()))
    items = Factory.for_table("items", lambda _f: {})
    categories = Factory.for_table("categories", lambda _f: {"name": "c"}).has(items, 2)
    created = await categories.create(db=db)
    assert await db.table("items").pluck("category_id") == [created["id"]] * 2


async def test_new_columns_are_read_with_their_types(db: DB) -> None:
    s = Schema(db)
    await s.create("seen", lambda t: (t.id(), t.string("name")))
    await db.table("seen").insert({"name": "a"})
    await db.table("seen").get()
    await s.alter("seen", lambda t: t.timestamp("at").nullable())
    await db.table("seen").update({"at": datetime(2026, 1, 1)})
    assert await db.table("seen").value("at") == datetime(2026, 1, 1)


async def test_dump_reloads_everything_sqlite_has(sqlite_db: DB) -> None:
    db, s = sqlite_db, Schema(sqlite_db)
    await s.create("notes", lambda t: (t.id(), t.string("body").default("a;b"), t.integer("n")))
    await db.exec("CREATE UNIQUE INDEX notes_lower ON notes (lower(body))")
    await db.exec("CREATE VIEW a_view AS SELECT body FROM notes")
    await db.exec(
        "CREATE TRIGGER notes_ai AFTER INSERT ON notes "
        "BEGIN UPDATE notes SET n = n + 1 WHERE id = new.id; SELECT ';'; END"
    )
    ddl = await dump_schema(db)
    await db.exec("DROP VIEW a_view")
    await s.drop_all_tables()
    await load_schema_dump(db, ddl)
    await db.table("notes").insert({"body": "x", "n": 1})
    assert await db.table("notes").pluck("n") == [2]
    assert await dump_schema(db) == ddl


async def test_dump_reloads_postgres_vectors_and_percent_signs() -> None:
    # A database of its own, as a dump covers every table that the connection can see.
    server, name = require_postgres(), f"karu_dump_{uuid.uuid4().hex[:8]}"
    admin = _open(server)
    await _autocommit(admin, f"CREATE DATABASE {name}")
    db = _open(urlunsplit(urlsplit(server)._replace(path=f"/{name}")))
    s = Schema(db)
    try:
        try:
            await s.ensure_vector_extension()
        except DBError:
            pytest.skip("pgvector is not installed on this server")
        await s.create(
            "docs",
            lambda t: (
                t.id(),
                t.vector("embedding", 3),
                t.string("rate").default("5%"),
                t.index("rate", where="rate like '5%'"),
            ),
        )
        ddl = await dump_schema(db)
        await s.drop_all_tables()
        await load_schema_dump(db, ddl)
        await db.table("docs").insert({"embedding": "[1,2,3]"})
        row = await db.table("docs").order_by_vector_distance("embedding", [1, 2, 3]).sole()
        assert row["rate"] == "5%"
        assert await dump_schema(db) == ddl
    finally:
        await db.close()
        await _autocommit(admin, f"DROP DATABASE {name}")
        await admin.close()


async def test_a_dump_and_its_records_load_together(sqlite_db: DB) -> None:
    async def never(_s: Schema) -> None:
        raise AssertionError("already part of the dump")

    dump = "-- karu-migration: m1\nCREATE TABLE a (id INTEGER);\nCREATE oops;"
    migrator = Migrator(sqlite_db, [Migration("m1", never)], schema_dump=dump)
    with pytest.raises(DBError):
        await migrator.run()
    assert not await Schema(sqlite_db).has_table("a")
    fixed = Migrator(
        sqlite_db, [Migration("m1", never)], schema_dump=dump.replace("CREATE oops;", "")
    )
    assert await fixed.run() == []
    assert await Schema(sqlite_db).has_table("a")


async def test_transactions_inside_the_foreign_key_free_block(db: DB) -> None:
    s = Schema(db)
    await _parent_and_child(s)
    ran: list[str] = []
    async with s.without_foreign_key_constraints():
        await db.table("members").insert({"id": 10, "team_id": 77})
        async with db.transaction() as tx:
            tx.after_commit(lambda: ran.append("committed"))
            await db.table("members").insert({"id": 11, "team_id": 78})
        with pytest.raises(ZeroDivisionError):
            async with db.transaction():
                await db.table("members").insert({"id": 12, "team_id": 79})
                raise ZeroDivisionError
        async with db.table("members").order_by("id").cursor() as rows:
            async for row in rows:
                await db.table("members").where("id", row["id"]).update({"team_id": 1})
    assert ran == ["committed"]
    assert await db.table("members").where("id", ">", 5).order_by("id").pluck("id") == [10, 11]
    with pytest.raises(ForeignKeyViolationError):
        await db.table("members").insert({"id": 13, "team_id": 80})


@pytest.mark.parametrize("name", ["movies", "cookies", "caches", "categories", "addresses"])
def test_factories_infer_keys_from_plural_tables(name: str) -> None:
    singular = {"movies": "movie", "cookies": "cookie", "caches": "cache"}
    singular |= {"categories": "category", "addresses": "address"}
    assert _infer_fk(Factory.for_table(name, lambda _f: {})) == f"{singular[name]}_id"


async def _drop_name(s: Schema) -> None:
    await s.alter("teams", lambda t: t.drop_column("name"))


async def test_migrations_can_rebuild_a_referenced_table(db: DB) -> None:
    s = Schema(db)
    await _parent_and_child(s)
    assert await Migrator(db, [Migration("drop_name", _drop_name)]).run() == ["drop_name"]
    assert not await s.has_column("teams", "name")
    assert await db.table("members").count() == 2
    with pytest.raises(ForeignKeyViolationError):
        await db.table("members").insert({"id": 3, "team_id": 9})


async def test_a_migration_that_breaks_foreign_keys_is_undone(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)

    async def up(schema: Schema) -> None:
        await _drop_name(schema)
        await schema.db.table("teams").delete()

    migrator = Migrator(sqlite_db, [Migration("break", up)])
    with pytest.raises(ForeignKeyViolationError, match="members -> teams"):
        await migrator.run()
    assert await s.has_column("teams", "name")
    assert await sqlite_db.table("teams").count() == 1
    assert not (await migrator.status())[0].ran


async def test_old_foreign_key_violations_do_not_block_migrations(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)
    async with s.without_foreign_key_constraints():
        await sqlite_db.table("members").insert({"id": 3, "team_id": 9})
    await Migrator(sqlite_db, [Migration("drop_name", _drop_name)]).run()
    assert await sqlite_db.table("members").count() == 3


async def test_factories_keep_attributes_of_a_subclass() -> None:
    class Tagged(Factory[dict[str, object]]):
        def __init__(self, tag: str) -> None:
            super().__init__(table="things")
            self.tag = tag

        def definition(self, fake: object) -> dict[str, object]:
            return {"tag": self.tag}

    assert Tagged("z").count(2).make_many() == [{"tag": "z"}, {"tag": "z"}]


async def test_orphans_may_be_renumbered_by_a_rebuild(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("parents", lambda t: t.id())
    await s.create(
        "kids",
        lambda t: (
            t.string("code").primary(),
            t.foreign_id("parent_id").constrained(),
            t.string("note").nullable(),
        ),
    )
    async with s.without_foreign_key_constraints():
        await sqlite_db.table("kids").insert_many([{"code": c, "parent_id": 9} for c in "abc"])
    await sqlite_db.table("kids").where("code", "a").delete()

    async def up(schema: Schema) -> None:
        await schema.alter("kids", lambda t: t.drop_column("note"))

    await Migrator(sqlite_db, [Migration("drop_note", up)]).run()
    assert await sqlite_db.table("kids").count() == 2


async def test_a_key_to_a_column_without_a_unique_index_does_not_block_migrations(
    sqlite_db: DB,
) -> None:
    await sqlite_db.exec("CREATE TABLE p (id INTEGER PRIMARY KEY, code TEXT)")
    await sqlite_db.exec("CREATE TABLE c (code TEXT REFERENCES p(code))")

    async def up(schema: Schema) -> None:
        await schema.create("x", lambda t: t.id())

    assert await Migrator(sqlite_db, [Migration("x", up)]).run() == ["x"]


async def test_a_column_used_by_a_trigger_is_not_dropped(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("notes", lambda t: (t.id(), t.string("b").nullable(), t.string("c").nullable()))
    await sqlite_db.exec("CREATE TABLE log (v TEXT)")
    await sqlite_db.exec(
        "CREATE TRIGGER notes_log AFTER INSERT ON notes BEGIN INSERT INTO log VALUES (new.b); END"
    )
    with pytest.raises(DBError, match="notes_log"):
        await s.alter("notes", lambda t: t.drop_column("b"))
    await s.alter("notes", lambda t: t.drop_column("c"))
    await sqlite_db.table("notes").insert({"b": "x"})
    assert await sqlite_db.table("log").count() == 1


async def test_long_index_names_are_dropped_by_their_full_name(sqlite_db: DB) -> None:
    s, name = Schema(sqlite_db), "ix_" + "y" * 70
    await s.create("notes", lambda t: (t.id(), t.string("b"), t.index("b", name=name)))
    await s.alter("notes", lambda t: t.drop_index(name))
    assert await s.indexes("notes") == []


async def test_foreign_keys_without_a_chosen_name_are_dropped_by_the_generated_one(db: DB) -> None:
    s = Schema(db)
    await s.create("teams", lambda t: t.id())
    await db.exec(
        "CREATE TABLE members (id INTEGER PRIMARY KEY, team_id BIGINT REFERENCES teams (id))"
    )
    await s.alter("members", lambda t: t.drop_foreign("fk_members_team_id"))
    assert await s.foreign_keys("members") == []


async def test_a_new_self_reference_is_refused_in_a_plain_transaction(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("nodes", lambda t: t.id())
    await sqlite_db.table("nodes").insert_many([{"id": 1}, {"id": 2}])

    async def add_parent() -> None:
        await s.alter(
            "nodes",
            lambda t: (
                t.foreign_id("parent_id").default(1).constrained("nodes", on_delete="cascade")
            ),
        )

    with pytest.raises(DialectCapabilityError):
        async with sqlite_db.transaction():
            await add_parent()
    async with s.transaction():
        await add_parent()
    assert await sqlite_db.table("nodes").count() == 2


async def test_a_key_can_be_renamed_dropped_and_declared_in_one_change(db: DB) -> None:
    s = Schema(db)
    await _parent_and_child(s)
    await s.alter(
        "members",
        lambda t: (
            t.drop_foreign("fk_members_team_id"),
            t.foreign_id("team_id").nullable().constrained(on_delete="set null").change(),
        ),
    )
    await s.alter(
        "members",
        lambda t: (
            t.rename_column("team_id", "group_id"),
            t.foreign_id("group_id").nullable().constrained("teams", on_delete="cascade").change(),
        ),
    )
    (key,) = await s.foreign_keys("members")
    assert key["constrained_columns"] == ["group_id"]
    assert key["options"]["ondelete"].lower() == "cascade"


async def test_a_column_used_by_a_view_is_not_dropped(db: DB) -> None:
    s = Schema(db)
    await s.create("notes", lambda t: (t.id(), t.text("b").nullable(), t.text("c").nullable()))
    await db.exec("CREATE VIEW note_list AS SELECT id, b FROM notes")
    with pytest.raises(DBError):
        await s.alter("notes", lambda t: t.drop_column("b"))
    await s.alter("notes", lambda t: t.drop_column("c"))
    assert await db.select("SELECT b FROM note_list") == []


async def test_column_types_are_read_again_after_a_rollback(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("notes", lambda t: (t.id(), t.string("day")))
    await sqlite_db.table("notes").insert({"id": 1, "day": "2026-01-01"})
    with pytest.raises(LookupError):
        async with s.transaction():
            await s.alter("notes", lambda t: t.date("day").change())
            await sqlite_db.table("notes").first()
            raise LookupError
    assert await sqlite_db.table("notes").value("day") == "2026-01-01"


async def test_rebuilds_keep_actions_of_keys_added_later(db: DB) -> None:
    s = Schema(db)
    await s.create("teams", lambda t: t.id())
    await s.create("members", lambda t: (t.id(), t.string("note").nullable()))
    await s.alter(
        "members",
        lambda t: t.foreign_id("team_id").nullable().constrained(on_delete="cascade"),
    )
    await s.alter("members", lambda t: t.drop_column("note"))
    await db.table("teams").insert({"id": 1})
    await db.table("members").insert({"id": 1, "team_id": 1})
    await db.table("teams").delete()
    assert await db.table("members").count() == 0


async def test_long_generated_key_names_can_be_dropped(db: DB) -> None:
    s, table = Schema(db), "organization_membership_invitations"
    column = "originating_organization_member_id"
    await s.create("users", lambda t: t.id())
    await s.create(table, lambda t: t.id())
    await s.alter(table, lambda t: t.foreign_id(column).nullable().constrained("users"))
    await s.alter(table, lambda t: t.drop_foreign(f"fk_{table}_{column}"))
    assert await s.foreign_keys(table) == []


async def test_orphans_are_found_in_tables_without_row_ids(sqlite_db: DB) -> None:
    await sqlite_db.exec("CREATE TABLE p (id INTEGER PRIMARY KEY)")
    await sqlite_db.exec(
        "CREATE TABLE c (k TEXT PRIMARY KEY, p_id INTEGER REFERENCES p(id)) WITHOUT ROWID"
    )
    with pytest.raises(ForeignKeyViolationError):
        async with Schema(sqlite_db).transaction():
            await sqlite_db.table("c").insert({"k": "a", "p_id": 1})


async def test_a_column_other_objects_need_is_not_dropped(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("users", lambda t: (t.id(), t.string("email").unique(), t.integer("n")))
    await s.create("logins", lambda t: (t.id(), t.string("email").references("users", "email")))
    await sqlite_db.exec(
        "CREATE TRIGGER count_logins AFTER INSERT ON logins BEGIN UPDATE users SET n = n + 1; END"
    )
    with pytest.raises(ForeignKeyViolationError, match="mismatch"):
        await s.alter("users", lambda t: t.drop_column("email"))
    with pytest.raises(DBError, match="count_logins"):
        await s.alter("users", lambda t: t.drop_column("n"))
    await sqlite_db.table("users").insert({"id": 1, "email": "a", "n": 0})
    await sqlite_db.table("logins").insert({"email": "a"})
    assert await sqlite_db.table("users").value("n") == 1


async def test_a_table_with_old_orphans_can_be_renamed(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)
    async with s.without_foreign_key_constraints():
        await sqlite_db.table("members").insert({"id": 3, "team_id": 9})
    async with s.transaction():
        await s.rename("teams", "groups")
        await s.rename("members", "people")
    assert await s.tables() == ["groups", "people"]


async def test_generated_columns_survive_later_changes(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("t", lambda t: (t.id(), t.string("a"), t.string("z").nullable()))
    await s.alter("t", lambda t: t.string("g").nullable().generated_as("a || ')x'", stored=False))
    await s.alter("t", lambda t: t.decimal("price").default(1))
    await s.alter("t", lambda t: t.drop_column("z"))
    await sqlite_db.table("t").insert({"id": 1, "a": "b"})
    assert await sqlite_db.table("t").value("g") == "b)x"


async def test_defaults_match_the_values_queries_send(db: DB) -> None:
    key, at = uuid.uuid4(), datetime(2026, 1, 1, 2, 3)
    await Schema(db).create(
        "t", lambda t: (t.id(), t.uuid("key").default(key), t.datetime("at").default(at))
    )
    await db.table("t").insert({"id": 1})
    assert await db.table("t").where("key", key).where("at", at).count() == 1


@pytest.mark.parametrize(
    ("column", "table"),
    [("settings_id", "settings"), ("category_id", "categories"), ("status_id", "statuses")],
)
def test_guessed_tables_are_plural_once(column: str, table: str) -> None:
    key = Blueprint("t").foreign_id(column).constrained().fk_ref
    assert key is not None
    assert key.ref_table == table


async def test_constraints_go_with_their_column(db: DB) -> None:
    s = Schema(db)
    await s.create("teams", lambda t: t.id())
    await s.create(
        "seats",
        lambda t: (
            t.string("code").primary(),
            t.integer("a"),
            t.integer("b"),
            t.foreign_id("team_id").nullable().constrained(),
            t.unique(["a", "b"]),
        ),
    )
    await s.alter("seats", lambda t: (t.drop_column("code"), t.drop_column("team_id")))
    await s.alter("seats", lambda t: t.drop_column("b"))
    await db.table("seats").insert_many([{"a": 1}, {"a": 1}])
    assert [c["name"] for c in await s.columns("seats")] == ["a"]


async def test_a_key_and_its_column_are_dropped_together(db: DB) -> None:
    s = Schema(db)
    await _parent_and_child(s)
    await s.alter(
        "members", lambda t: (t.drop_foreign("fk_members_team_id"), t.drop_column("team_id"))
    )
    assert await s.foreign_keys("members") == []


async def test_functions_named_like_a_dropped_column_keep_their_index_and_check(
    sqlite_db: DB,
) -> None:
    s = Schema(sqlite_db)
    await sqlite_db.exec(
        'CREATE TABLE t (title TEXT, length INT, "desc" INT, CHECK (length(title) > 1))'
    )
    await sqlite_db.exec("CREATE INDEX by_length ON t (length(title))")
    await sqlite_db.exec("CREATE INDEX by_title ON t (title DESC)")
    await sqlite_db.exec('CREATE INDEX by_desc ON t ("desc")')
    await s.alter("t", lambda t: t.drop_column("length", "desc"))
    names = await sqlite_db.select("SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY 1")
    assert [row["name"] for row in names] == ["by_length", "by_title"]
    with pytest.raises(DBError):
        await sqlite_db.table("t").insert({"title": "x"})


async def test_dumps_keep_comments(sqlite_db: DB, tmp_path: Path) -> None:
    await sqlite_db.exec("CREATE TABLE d (b INT)")
    await sqlite_db.exec("CREATE INDEX first ON d (b) WHERE b > 0 -- note")
    await sqlite_db.exec("CREATE INDEX second ON d (b)")
    copy = _open(f"sqlite:///{tmp_path / 'copy.db'}")
    try:
        await load_schema_dump(copy, await dump_schema(sqlite_db))
        assert len(await Schema(copy).indexes("d")) == 2
    finally:
        await copy.close()


async def test_columns_named_like_keywords_are_dropped_with_their_checks(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("t", lambda t: (t.id(), t.string("key"), t.check("key <> ''")))
    await s.alter("t", lambda t: t.drop_column("key"))
    assert not await s.has_column("t", "key")


async def test_foreign_keys_are_on_again_after_a_failed_commit(
    sqlite_db: DB, tmp_path: Path
) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)
    await _autocommit(sqlite_db, "PRAGMA journal_mode = DELETE")
    await _autocommit(sqlite_db, "PRAGMA busy_timeout = 10")
    reader = sqlite3.connect(tmp_path / "s.db")
    with contextlib.closing(reader), pytest.raises(DBError, match="locked"):
        async with s.transaction():
            await sqlite_db.table("teams").insert({"id": 2, "name": "b"})
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM teams").fetchall()
    assert await sqlite_db.scalar("PRAGMA foreign_keys") == 1
    assert await sqlite_db.table("teams").count() == 1


async def test_a_cancelled_schema_transaction_reports_the_timeout(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("t", lambda t: t.id())

    async def wait_for_lock() -> None:
        async with s.transaction():
            raise AssertionError("got the lock")

    async with sqlite_db.transaction():
        waiting = asyncio.create_task(wait_for_lock(), context=contextvars.Context())
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(waiting, 0.2)
    assert await sqlite_db.scalar("PRAGMA foreign_keys") == 1


async def test_changing_a_generated_column_keeps_its_expression(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("t", lambda t: (t.id(), t.integer("g").generated_as("id * 2")))
    await sqlite_db.table("t").insert({"id": 1})
    await s.alter("t", lambda t: t.big_integer("g").nullable().change())
    await sqlite_db.table("t").insert({"id": 2})
    assert await sqlite_db.table("t").pluck("g") == [2, 4]


async def test_a_key_keeps_its_name_when_its_column_is_renamed(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)
    async with s.without_foreign_key_constraints():
        await sqlite_db.table("members").insert({"id": 3, "team_id": 9})
    async with s.transaction():
        await s.alter("members", lambda t: t.rename_column("team_id", "squad_id"))
    await s.alter("members", lambda t: t.foreign_id("team_id").nullable().constrained())
    await s.alter("members", lambda t: t.check("squad_id > 0"))
    keys = await sqlite_db.select("SELECT \"from\" FROM pragma_foreign_key_list('members')")
    assert sorted(key["from"] for key in keys) == ["squad_id", "team_id"]


async def test_old_orphans_do_not_block_other_changes_to_their_column(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await _parent_and_child(s)
    async with s.without_foreign_key_constraints():
        await sqlite_db.table("members").insert({"id": 3, "team_id": 9})
    await s.alter(
        "members",
        lambda t: (t.rename_column("team_id", "squad_id"), t.string("squad_id").change()),
    )
    async with s.transaction():
        await s.rename("members", "people")
    assert await sqlite_db.table("people").count() == 3


async def test_keywords_in_comments_do_not_stop_a_rebuild(sqlite_db: DB) -> None:
    await sqlite_db.exec(
        'CREATE TABLE t (id INTEGER PRIMARY KEY, -- no collate\n"collate" INT, x INT)'
    )
    await Schema(sqlite_db).alter("t", lambda t: t.drop_column("x"))
    assert not await Schema(sqlite_db).has_column("t", "x")


async def test_column_types_read_before_the_commit_are_not_kept(sqlite_db: DB) -> None:
    s = Schema(sqlite_db)
    await s.create("t", lambda t: t.id())
    await sqlite_db.table("t").insert({"id": 1})

    async def read() -> None:
        await sqlite_db.table("t").get()

    at = datetime(2026, 1, 1)
    async with s.transaction():
        await s.alter("t", lambda t: t.datetime("at").default(at))
        await asyncio.create_task(read(), context=contextvars.Context())
    assert await sqlite_db.table("t").value("at") == at


async def test_a_cancelled_schema_transaction_turns_foreign_keys_back_on(
    sqlite_db: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    await Schema(sqlite_db).create("t", lambda t: t.id())
    execute, started = aiosqlite.Connection.execute, asyncio.Event()

    async def slow(self: aiosqlite.Connection, sql: str, *args: object) -> object:
        if sql == "PRAGMA foreign_keys = ON":
            started.set()
            await asyncio.sleep(0.05)
        return await execute(self, sql, *args)

    async def change() -> None:
        async with Schema(sqlite_db).transaction():
            pass

    monkeypatch.setattr(aiosqlite.Connection, "execute", slow)
    task = asyncio.create_task(change())
    await started.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await sqlite_db.select("PRAGMA foreign_keys"))[0]["foreign_keys"] == 1
    assert await sqlite_db.table("t").count() == 0


async def test_rebuilds_keep_the_expression_of_each_generated_column(sqlite_db: DB) -> None:
    await sqlite_db.exec(
        """CREATE TABLE o (n INTEGER CHECK (n > 0), price NUMERIC(10, 2) DEFAULT 1,
        subtotal INTEGER GENERATED ALWAYS AS (n * 2), -- not the total
        note TEXT DEFAULT 'total AS (', "total" INTEGER AS (max(n, 2) + 5) STORED,
        l$x INTEGER GENERATED ALWAYS AS (n * 4), 'a b' INTEGER AS (n * 6),
        l INTEGER GENERATED ALWAYS AS (n * 3))"""
    )
    await sqlite_db.table("o").insert({"n": 1})
    await Schema(sqlite_db).alter("o", lambda t: t.check("n > 0"))
    row = await sqlite_db.table("o").first()
    assert row is not None
    names = ("subtotal", "total", "l$x", "a b", "l")
    assert [row[name] for name in names] == [2, 7, 4, 6, 3]


async def test_a_transaction_cancelled_after_its_commit_is_over(
    sqlite_db: DB, monkeypatch: pytest.MonkeyPatch
) -> None:
    await Schema(sqlite_db).create("t", lambda t: t.id())
    current = asyncio.current_task()
    assert current is not None

    def cancel(_tx: object) -> list[object]:
        current.cancel()
        return []

    with pytest.raises(asyncio.CancelledError):
        async with sqlite_db.sqlite_transaction_without_foreign_keys() as tx:
            await sqlite_db.table("t").insert({"id": 1})
            monkeypatch.setattr(type(tx), "pop_commit", cancel)
    current.uncancel()
    assert not sqlite_db.in_transaction()
    assert await sqlite_db.table("t").count() == 1
