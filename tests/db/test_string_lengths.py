"""SQLite refuses a text that is longer than its column, as PostgreSQL does."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest

from karu.config import DatabaseConfig, SecretStr
from karu.db import DB, DBError, open_db
from karu.migrate._checks import find_problems
from karu.schema import Schema


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(handle).drop_if_exists("lengths")
        yield handle
        await Schema(handle).drop_if_exists("lengths")
    finally:
        await handle.close()


@pytest.fixture
async def sqlite_db() -> AsyncGenerator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    try:
        yield handle
    finally:
        await handle.close()


async def _refuses(db: DB, value: str, column: str = "name") -> None:
    with pytest.raises(DBError):
        await db.table("lengths").insert({column: value})


async def test_a_text_fits_its_column_or_is_refused(db: DB) -> None:
    await Schema(db).create(
        "lengths",
        lambda t: (
            t.id(),
            t.string("name", 3).nullable(),
            t.string("title").nullable(),
            t.text("body").nullable(),
        ),
    )
    # Characters count, not bytes.
    await db.table("lengths").insert({"name": "äß€", "title": "x" * 255, "body": "x" * 9000})
    await _refuses(db, "abcd")
    await _refuses(db, "x" * 256, "title")
    with pytest.raises(DBError):
        await db.exec("INSERT INTO lengths (name) VALUES ('abcd')")
    with pytest.raises(DBError):
        await db.table("lengths").update({"name": "abcd"})
    assert await db.table("lengths").pluck("name") == ["äß€"]


async def test_an_added_column_has_a_length(db: DB) -> None:
    schema = Schema(db)
    await schema.create("lengths", lambda t: t.id())
    await schema.alter("lengths", lambda t: t.string("name", 3).nullable())
    await _refuses(db, "abcd")


async def test_change_replaces_the_length(db: DB) -> None:
    schema = Schema(db)
    await schema.create("lengths", lambda t: (t.id(), t.string("name", 3).nullable()))
    await schema.alter("lengths", lambda t: t.string("name", 5).nullable().change())
    await db.table("lengths").insert({"name": "abcde"})
    await _refuses(db, "abcdef")
    with pytest.raises(DBError):
        await schema.alter("lengths", lambda t: t.string("name", 4).nullable().change())
    assert await db.table("lengths").pluck("name") == ["abcde"]
    await schema.alter("lengths", lambda t: t.text("name").nullable().change())
    await db.table("lengths").insert({"name": "x" * 300})


async def test_a_renamed_column_keeps_its_length(db: DB) -> None:
    schema = Schema(db)
    await schema.create("lengths", lambda t: (t.id(), t.string("name", 3).nullable()))
    await schema.alter("lengths", lambda t: t.rename_column("name", "label"))
    await _refuses(db, "abcd", "label")
    await schema.alter("lengths", lambda t: t.string("label", 5).nullable().change())
    await db.table("lengths").insert({"label": "abcde"})
    await _refuses(db, "abcdef", "label")


async def test_a_table_from_before_keeps_working(sqlite_db: DB) -> None:
    schema = Schema(sqlite_db)
    await sqlite_db.exec("CREATE TABLE lengths (id INTEGER PRIMARY KEY, name VARCHAR(3))")
    await sqlite_db.table("lengths").insert_many([{"name": "abcd"}, {"name": "abc"}])
    await schema.alter("lengths", lambda t: t.integer("stock").default(0))
    await sqlite_db.table("lengths").insert({"name": "abcdef"})

    (problem,) = await find_problems(sqlite_db)
    assert "2 value(s) of 'name' are not a valid string(3)" in problem
    with pytest.raises(DBError, match=r"lengths\.name.*string\(3\)"):
        await schema.alter("lengths", lambda t: t.string("name", 3).nullable().change())
    await sqlite_db.exec("UPDATE lengths SET name = substr(name, 1, 3)")
    await schema.alter("lengths", lambda t: t.string("name", 3).nullable().change())
    assert await find_problems(sqlite_db) == []
    await _refuses(sqlite_db, "abcd")
