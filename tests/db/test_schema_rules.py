"""Rules over several columns, dropping them, and repairing those that 0.2.1 made wrongly."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from typing import Any

import pytest

from karu import App, Options
from karu._internal.json import SecretStr
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, UniqueViolationError, open_db
from karu.migrate import Migration, Migrator
from karu.migrate._checks import find_problems
from karu.schema import Blueprint, Schema
from karu.testing import TestClient


@pytest.fixture
async def db(db_url: str) -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
async def sqlite_db() -> AsyncGenerator[DB]:
    database = open_db(DatabaseConfig(url=SecretStr("sqlite:///:memory:")))
    try:
        yield database
    finally:
        await database.close()


def _translations(t: Blueprint) -> None:
    t.id()
    t.integer("article_id")
    t.string("locale", 5)


async def _create(s: Schema) -> None:
    await s.create("translations", lambda t: (_translations(t), t.unique("article_id", "locale")))


async def _repair(s: Schema) -> None:
    rules = await s.unique_constraints("translations") + await s.indexes("translations")
    if any(rule["name"] == "locale" for rule in rules):
        await s.alter(
            "translations",
            lambda t: (t.drop_unique("locale"), t.unique("article_id", "locale")),
        )


async def _assert_both_columns_are_unique(db: DB) -> None:
    rows = db.table("translations")
    await rows.insert({"article_id": 1, "locale": "ar"})
    await rows.insert({"article_id": 1, "locale": "en"})
    with pytest.raises(UniqueViolationError):
        await rows.insert({"article_id": 1, "locale": "en"})


@pytest.mark.parametrize("add", ["unique", "index", "primary"])
def test_rules_take_names_or_one_list(add: str) -> None:
    def columns(*args: Any, **kwargs: Any) -> Any:
        t = Blueprint("t")
        getattr(t, add)(*args, **kwargs)
        return t.primary_keys or (t.uniques + t.indexes)[0].columns

    assert columns("a", "b") == columns(["a", "b"]) == columns(("a", "b"), name="n") == ("a", "b")
    with pytest.raises(TypeError, match="name="):
        columns(["a", "b"], "my_name")
    with pytest.raises(ValueError, match="At least one"):
        columns()


async def test_a_unique_rule_covers_all_its_columns(db: DB) -> None:
    await _create(Schema(db))
    await _assert_both_columns_are_unique(db)


async def test_unique_rules_are_dropped_by_name(db: DB) -> None:
    s = Schema(db)
    await s.create(
        "t",
        lambda t: (
            t.string("a").unique(),
            t.string("b"),
            t.string("c"),
            t.unique("b", "c", name="pair"),
            t.index("c", name="c_once", unique=True),
        ),
    )
    await s.alter("t", lambda t: t.string("d").nullable().unique())
    row = {"a": "x", "b": "x", "c": "x", "d": "x"}
    await db.table("t").insert(row)
    with pytest.raises(DBError, match=r"no such unique rule.*c_once, pair, uq_t_a, uq_t_d"):
        await s.alter("t", lambda t: t.drop_unique("b"))
    await s.alter(
        "t",
        lambda t: [t.drop_unique(name) for name in ("uq_t_a", "pair", "c_once", "uq_t_d")],
    )
    await db.table("t").insert(row)
    assert await db.table("t").count() == 2


async def _made_by_021(s: Schema) -> None:
    """What ``unique("article_id", "locale")`` and ``index("locale", "id")`` were read as."""
    await s.create(
        "translations",
        lambda t: (
            _translations(t),
            t.unique("article_id", name="locale"),
            t.index("locale", name="id"),
        ),
    )


async def test_rules_that_021_misread_are_found_and_repaired(db_url: str) -> None:
    env = read_testing_env({"DB_URL": db_url})
    created = Migration("m1", _made_by_021)
    async with TestClient(App(Options(migrations=[created], env=env))) as client:
        migrated = await client.command().run("migrate")
        assert 'unique("article_id", "locale")' in migrated.output
        found = await client.command().run("migrate:check")
        assert found.exit_code == 1
        assert 'index("locale", "id")' in found.output

    async def repair(s: Schema) -> None:
        await _repair(s)
        await s.alter("translations", lambda t: (t.drop_index("id"), t.index("locale", "id")))

    migrations = [created, Migration("m2", repair)]
    async with TestClient(App(Options(migrations=migrations, env=env))) as client:
        assert "WARN" not in (await client.command().run("migrate")).output
        assert (await client.command().run("migrate:check")).exit_code == 0
        await _assert_both_columns_are_unique(client.app.db)


async def test_the_repair_leaves_a_correct_database_alone(db: DB) -> None:
    await Migrator(db, [Migration("m1", _create), Migration("m2", _repair)]).run()
    await _assert_both_columns_are_unique(db)


async def test_a_repair_keeps_rows_that_reference_the_table(db: DB) -> None:
    async def children(s: Schema) -> None:
        await s.create(
            "notes",
            lambda t: t.foreign_id("translation_id").constrained(on_delete="cascade"),
        )
        await s.db.table("translations").insert({"id": 7, "article_id": 7, "locale": "en"})
        await s.db.table("notes").insert({"translation_id": 7})

    steps = [_made_by_021, children, _repair]
    await Migrator(db, [Migration(f"m{n}", up) for n, up in enumerate(steps)]).run()
    assert await db.table("notes").count() == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.drop_column("nmae"), r"drop_column\('nmae'\).*'t'.*id, name"),
        (lambda t: t.rename_column("nmae", "x"), r"rename_column\('nmae'\)"),
        (lambda t: t.string("nmae").change(), r"change\('nmae'\)"),
        (lambda t: t.unique("name", "nmae"), r"unique\(\).*'nmae'.*name="),
        (lambda t: (t.drop_column("name"), t.index("name")), r"index\(\).*'name'"),
    ],
)
async def test_unknown_columns_are_named(
    db: DB, change: Callable[[Blueprint], Any], message: str
) -> None:
    s = Schema(db)
    await s.create("t", lambda t: (t.id(), t.string("name")))
    with pytest.raises(DBError, match=message):
        await s.alter("t", change)


async def test_a_new_table_refuses_what_it_cannot_have(db: DB) -> None:
    s = Schema(db)
    with pytest.raises(DBError, match=r"To name the rule, pass name="):
        await s.create("users", lambda t: (t.string("email"), t.unique("email", "users_email_uq")))
    with pytest.raises(ValueError, match=r"drop_column\(\), change\(\)"):
        await s.create("users", lambda t: (t.string("email").change(), t.drop_column("x")))
    assert "users" not in await s.tables()


async def test_every_misread_rule_on_one_column_is_found_and_repaired(sqlite_db: DB) -> None:
    db = sqlite_db  # PostgreSQL merges such rules when it creates the table
    s = Schema(db)
    await s.create(
        "posts",
        lambda t: (
            t.string("tenant").unique(),
            t.string("email"),
            t.string("slug"),
            t.integer("n"),
            t.unique("tenant", name="email"),
            t.unique("tenant", name="slug"),
            t.index("tenant", name="n", unique=True, where="n > 0"),
        ),
    )
    problems = await find_problems(db)
    assert len(problems) == 3
    assert 'index("tenant", "n", unique=True, where=' in problems[2]
    names = {rule["name"] for rule in await s.unique_constraints("posts")}
    assert names == {"uq_posts_tenant", "email", "slug"}
    await s.alter(
        "posts",
        lambda t: (
            t.drop_unique("email"),
            t.unique("tenant", "email"),
            t.drop_unique("slug"),
            t.unique("tenant", "slug"),
        ),
    )
    names = {rule["name"] for rule in await s.unique_constraints("posts")}
    assert names == {"uq_posts_tenant", "uq_posts_tenant_email", "uq_posts_tenant_slug"}


async def test_a_unique_rule_is_dropped_together_with_its_column(db: DB) -> None:
    s = Schema(db)
    await s.create("n", lambda t: (t.id(), t.string("a"), t.string("b"), t.unique("a", "b")))
    await s.alter("n", lambda t: (t.drop_unique("uq_n_a_b"), t.drop_column("b")))
    assert [col["name"] for col in await s.columns("n")] == ["id", "a"]


async def test_sqlite_drops_a_unique_index_without_a_rebuild(sqlite_db: DB) -> None:
    db, s = sqlite_db, Schema(sqlite_db)
    await db.exec("CREATE TABLE t (A TEXT COLLATE NOCASE)")  # which can't be rebuilt
    await s.alter("t", lambda t: t.string("d").nullable().unique())
    await s.alter("t", lambda t: t.drop_unique("uq_t_d"))
    await s.alter("t", lambda t: t.rename_column("a", "c"))
    assert [col["name"] for col in await s.columns("t")] == ["c", "d"]


async def test_altering_a_missing_table_says_so(db: DB) -> None:
    with pytest.raises(DBError, match="no such table: nope"):
        await Schema(db).alter("nope", lambda t: t.string("x").nullable())


async def test_migrate_warns_after_loading_an_old_dump(db_url: str) -> None:
    created = Migration("m1", _made_by_021)
    env = read_testing_env({"DB_URL": db_url})
    async with TestClient(App(Options(migrations=[created], env=env))) as client:
        await client.command().run("migrate")
        fresh = await client.command().run("migrate:fresh", "--force")
        assert 'unique("article_id", "locale")' in fresh.output


async def test_sqlite_tables_made_with_raw_sql_keep_the_right_rules(sqlite_db: DB) -> None:
    db, s = sqlite_db, Schema(sqlite_db)
    await db.exec(
        'CREATE TABLE t (id INTEGER, a INTEGER, b TEXT UNIQUE, CONSTRAINT "ck" CHECK (a > 0), '
        'CONSTRAINT "u" UNIQUE (A), CONSTRAINT "v" UNIQUE (a, "b"))'
    )
    rules = await s.unique_constraints("t")
    assert [(r["name"], r["column_names"]) for r in rules] == [
        (None, ["b"]),
        ("u", ["a"]),
        ("v", ["a", "b"]),
    ]
    await s.alter("t", lambda t: (t.drop_column("id"), t.drop_unique("u")))
    await db.table("t").insert_many([{"a": 1, "b": "x"}, {"a": 1, "b": "y"}])
    with pytest.raises(UniqueViolationError):
        await db.table("t").insert({"a": 2, "b": "x"})


async def test_a_unique_rule_that_a_foreign_key_needs_is_kept(db: DB) -> None:
    s = Schema(db)
    await s.create("p", lambda t: t.id())
    await s.alter("p", lambda t: t.string("code").nullable().unique())
    await s.create("c", lambda t: t.string("code").references("p", "code"))
    with pytest.raises(DBError):
        await s.alter("p", lambda t: t.drop_unique("uq_p_code"))
    await db.table("p").insert({"code": "x"})
    await db.table("c").insert({"code": "x"})


async def test_unusual_sql_of_unique_rules_is_read(sqlite_db: DB) -> None:
    db, s = sqlite_db, Schema(sqlite_db)
    await db.exec(
        "CREATE TABLE t (id INTEGER, x INTEGER, \"a,b\" TEXT DEFAULT 'constraint q unique (x)', "
        "CONSTRAINT one CHECK (x > 0) CONSTRAINT two UNIQUE (x) /* CONSTRAINT no UNIQUE (id) */ "
        'CONSTRAINT three UNIQUE ("a,b", x))'
    )
    expected = [("two", ["x"]), ("three", ["a,b", "x"])]
    rules = await s.unique_constraints("t")
    assert [(r["name"], r["column_names"]) for r in rules] == expected
    await s.alter("t", lambda t: t.drop_column("id"))
    rules = await s.unique_constraints("t")
    assert sorted((r["name"], r["column_names"]) for r in rules) == sorted(expected)
