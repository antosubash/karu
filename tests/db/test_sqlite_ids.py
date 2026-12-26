"""The ids of deleted rows, which ``t.id()`` doesn't give again on any database."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.migrate import Migration, Migrator
from karu.schema import Blueprint, Schema, dump_schema, load_schema_dump


@pytest.fixture
async def db(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    yield db
    await db.close()


@pytest.fixture
async def sqlite_db(tmp_path: Path) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite:///{tmp_path / 'ids.db'}")))
    yield db
    await db.close()


def _notes(t: Blueprint) -> None:
    t.id()
    t.string("body").nullable()
    t.integer("size").default(0)


async def _add(db: DB, table: str = "notes", key: str = "id") -> int:
    res = await db.table(table).insert({"body": "a"}, returning=(key,))
    return res.rows[0][key]


async def _fill_and_empty(db: DB) -> None:
    assert [await _add(db) for _ in range(3)] == [1, 2, 3]
    await db.table("notes").delete()


CHANGES: dict[str, Callable[[Blueprint], Any]] = {
    "nothing": lambda t: t.string("title").nullable(),
    "a type": lambda t: t.text("body").nullable().change(),
    "the id": lambda t: t.id().change(),
    "the id to an integer": lambda t: t.integer("id").change(),
    "a new rule": lambda t: t.check("size >= 0"),
    "a dropped column": lambda t: t.drop_column("size"),
    "a dropped column and a type": lambda t: (
        t.drop_column("size"),
        t.text("body").nullable().change(),
    ),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
async def test_the_ids_of_deleted_rows_are_not_given_again(
    db: DB, change: Callable[[Blueprint], Any]
) -> None:
    schema = Schema(db)
    await schema.create("notes", _notes)
    await _fill_and_empty(db)
    await schema.alter("notes", change)
    assert await _add(db) == 4
    await db.table("notes").delete()
    await schema.alter(
        "notes", change if change is CHANGES["the id"] else lambda t: t.index("body")
    )
    assert await _add(db) == 5


async def test_renames_keep_the_last_id(db: DB) -> None:
    schema = Schema(db)
    await schema.create("notes", _notes)
    await _fill_and_empty(db)
    await schema.rename("notes", "memos")
    await schema.alter("memos", lambda t: t.rename_column("id", "number"))
    assert await _add(db, "memos", "number") == 4


async def test_ids_that_are_given_count_too(sqlite_db: DB) -> None:
    await Schema(sqlite_db).create("notes", _notes)
    await sqlite_db.table("notes").insert_many([{"id": 7, "body": "a"}, {"id": 5, "body": "b"}])
    await sqlite_db.table("notes").delete()
    assert await _add(sqlite_db) == 8


async def test_an_undone_change_keeps_the_last_id(sqlite_db: DB) -> None:
    schema = Schema(sqlite_db)
    await schema.create("notes", _notes)
    await _fill_and_empty(sqlite_db)
    with pytest.raises(RuntimeError):
        async with schema.transaction():
            await schema.alter("notes", CHANGES["a type"])
            await _add(sqlite_db)
            raise RuntimeError
    assert await _add(sqlite_db) == 4


async def test_an_older_table_changes_only_when_its_id_is_declared_again(sqlite_db: DB) -> None:
    schema = Schema(sqlite_db)
    await sqlite_db.exec("CREATE TABLE notes (id INTEGER NOT NULL, body TEXT, PRIMARY KEY (id))")
    for expected in (1, 1):
        assert await _add(sqlite_db) == expected
        await sqlite_db.table("notes").delete()
        await schema.alter("notes", lambda t: t.string("body").nullable().change())
    await schema.alter("notes", lambda t: t.id().change())
    assert await _add(sqlite_db) == 1
    await sqlite_db.table("notes").delete()
    assert await _add(sqlite_db) == 2


@pytest.mark.parametrize(
    ("change", "key"),
    [
        (lambda t: t.big_integer("id").change(), "BIGINT"),
        (lambda t: t.uuid("id").change(), "VARCHAR(36)"),
    ],
    ids=["big integer", "uuid"],
)
async def test_an_id_can_become_a_key_that_is_always_given(
    sqlite_db: DB, change: Callable[[Blueprint], Any], key: str
) -> None:
    await Schema(sqlite_db).create("notes", _notes)
    await _add(sqlite_db)
    await Schema(sqlite_db).alter("notes", change)
    sql = await sqlite_db.scalar("SELECT sql FROM sqlite_master WHERE name = 'notes'")
    assert f"id {key} NOT NULL" in sql
    assert "AUTOINCREMENT" not in sql
    assert await sqlite_db.table("notes").count() == 1


@pytest.mark.parametrize(
    ("create", "change", "counts_on"),
    [
        (
            lambda t: (t.big_integer("id").primary(), t.string("body"), t.integer("old")),
            lambda t: (t.drop_column("old"), t.id().change()),
            True,
        ),
        (
            lambda t: (t.id(), t.string("body"), t.integer("old").nullable()),
            lambda t: (t.drop_column("old"), t.big_integer("id").change()),
            False,
        ),
    ],
    ids=["to an id", "from an id"],
)
async def test_a_key_changes_while_a_column_is_dropped(
    sqlite_db: DB,
    create: Callable[[Blueprint], Any],
    change: Callable[[Blueprint], Any],
    counts_on: bool,
) -> None:
    await Schema(sqlite_db).create("notes", create)
    await Schema(sqlite_db).alter("notes", change)
    sql = await sqlite_db.scalar("SELECT sql FROM sqlite_master WHERE name = 'notes'")
    assert ("AUTOINCREMENT" in sql) is counts_on


async def test_an_id_named_as_the_key_counts_on(sqlite_db: DB) -> None:
    await Schema(sqlite_db).create("notes", lambda t: (t.id(), t.string("body"), t.primary("id")))
    await sqlite_db.table("notes").insert({"body": "a"})
    await sqlite_db.table("notes").delete()
    await sqlite_db.table("notes").insert({"body": "b"})
    assert await sqlite_db.table("notes").value("id") == 2


async def test_an_id_column_can_stand_beside_a_key_of_other_columns(sqlite_db: DB) -> None:
    with pytest.warns(match="primary_key"):  # the id isn't the key
        await Schema(sqlite_db).create(
            "notes", lambda t: (t.id(), t.string("slug"), t.primary("slug"))
        )
    await sqlite_db.table("notes").insert({"id": 1, "slug": "a"})
    assert await sqlite_db.table("notes").count() == 1


@pytest.mark.parametrize("key", [lambda t: t.uuid("id").primary(), lambda t: t.id()])
async def test_an_id_column_can_join_a_table_with_another_key(
    sqlite_db: DB, key: Callable[[Blueprint], Any]
) -> None:
    schema = Schema(sqlite_db)
    await schema.create("notes", lambda t: (key(t), t.string("body")))
    with pytest.warns(match="primary_key"):  # the new column doesn't replace the key
        await schema.alter("notes", lambda t: t.id("number"))
    await sqlite_db.table("notes").insert({"id": 1, "body": "a", "number": 5})
    assert await sqlite_db.table("notes").count() == 1


async def test_a_new_id_column_counts_on(sqlite_db: DB) -> None:
    schema = Schema(sqlite_db)
    await schema.create("notes", _notes)
    await _fill_and_empty(sqlite_db)
    await schema.alter("notes", lambda t: t.drop_column("id"))
    await schema.alter("notes", lambda t: t.id())
    assert await _add(sqlite_db) == 1
    await sqlite_db.table("notes").delete()
    assert await _add(sqlite_db) == 2


async def test_the_table_that_sqlite_counts_in_stays_out_of_the_way(sqlite_db: DB) -> None:
    schema = Schema(sqlite_db)
    migration = Migration(name="m1", up=lambda s: s.create("notes", _notes))
    migrator = Migrator(sqlite_db, [migration])
    await migrator.run()
    await _fill_and_empty(sqlite_db)
    assert await schema.tables() == ["migrations", "notes"]
    dump = await dump_schema(sqlite_db)
    assert "sqlite_sequence" not in dump

    await migrator.fresh()
    assert await _add(sqlite_db) == 1
    await schema.drop_all_tables()
    await load_schema_dump(sqlite_db, dump)
    assert await _add(sqlite_db) == 1
    await sqlite_db.table("notes").delete()
    assert await _add(sqlite_db) == 2
