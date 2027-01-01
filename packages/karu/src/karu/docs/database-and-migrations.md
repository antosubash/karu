# Database and Migrations

Database features require `karu[sqlite]` or `karu[postgres]` (both include `sqlalchemy[asyncio]` and `alembic`). The query builder and migrations use **SQLAlchemy Core** and local Alembic `Operations`, never the global `alembic.op`. [Models](models-and-factories.md) are SQLAlchemy ORM classes.

## Opening a Database (`karu.db`)

Configure `DatabaseConfig` via `DB_URL` / `DB_READ_URLS` (and `DatabaseConfig(sticky=True)` in code for read-after-write stickiness) or construct a `DB` explicitly:

```python
from karu.config import DatabaseConfig
from karu.db import open_db

db = open_db(DatabaseConfig())  # defaults to sqlite+aiosqlite:///storage/karu.db
```

On an `App`, pass `Options(db=db)` (or let `app.db` open it lazily from `cfg.database`). In `Options.configure(cfg, env)`, update `cfg.database` (not `cfg.db`).

**PostgreSQL sessions use UTC.** Every connection that Karu opens, also to a replica, has the session time zone UTC, whatever the server, the role or `options` in `DB_URL` say. The other `options` stay as they are. So raw SQL such as `now()::date` and `date_trunc('day', created_at)` counts the days in UTC, as `where_date()` does, and a date with a time zone is stored in UTC in a column without one. The other way round, text or a date without a time zone counts as UTC in a `timestamp_tz` column, when you store it, compare with it, or change a `timestamp` column to `timestamp_tz`. If the stored values are in another zone, say so: `t.timestamp_tz("starts_at").change(using="starts_at AT TIME ZONE 'Europe/Berlin'")`. For the days of another zone, name it: `(now() AT TIME ZONE 'Europe/Berlin')::date`. If the server uses another zone, a new connection sends `SET TIME ZONE 'UTC'`. PgBouncer keeps that for each client, also in transaction mode. If your pooler doesn't, set the zone for the role: `ALTER ROLE app SET timezone = 'UTC'`.

Key top-level helpers in `karu.db`:

- Query entrypoints: `table(name)`, `select`, `select_first`, `select_one`, `scalar`, `cursor`, `exec`, `values`, `raw`.
- Transactions: `transaction()`, `in_transaction()`, `observe_transaction(...)`, `TransactionScope`, `TransactionObserver`, `BaseTransactionObserver`.
- Replicas & dialects: `writer()`, `get_dialect`, `PostgresDialect`, `SQLiteDialect`, `Dialect`, `DialectCapabilityError`, `normalize_db_url`, `is_sqlite_memory`, `is_connection_lost`.
- Types & errors: `JSON`, `Vector`, `RawExpr`, `ExecResult`, `QueryEvent`, `QueryListener`, `PasswordProvider`, `TableRegistry`, `DBError`, `ConnectionLostError`, `ForeignKeyViolationError`, `CheckViolationError`, `InvalidIdentifierError`, `MultipleRowsError`, `NotFoundError`, `NotNullViolationError`, `NulCharacterError`, `TransactionConcurrencyError`, `UniqueViolationError`, `translate_db_error`, `validate_identifier`.

## Query Builder (`db.Query`)

**Raw rows and types.** On SQLite, plain single-table builder reads (`db.table("t")...get()/first()`) return columns declared `DATETIME` / `TIMESTAMP` / `DATE` as `datetime` / `date`, and those declared `NUMERIC(10, 2)` as `Decimal` (declared types are read once per table via `PRAGMA table_info` and cached on the `DB`), matching Postgres. Joins, `RawExpr` selects and raw SQL (`db.select(...)`, `db.exec(...)`) are *not* converted — they return whatever the driver gives. Model hydration is unaffected. Builder writes do not JSON-encode `dict` values: passing a `dict` raises `TypeError`; wrap it as `db.JSON({...})` or write through a model column typed with `orm.Json`. `ExecResult.rowcount` is the affected-row count: an `upsert` without update columns counts only the rows it inserted, and one with them counts inserted and updated rows. Pass `returning=` to get columns of those rows in `ExecResult.rows`.

`Query` is immutable — every chained method returns a new query:

```python
from karu import db

rows = await (
    db.table("posts")
    .select("id", "title", "published_at")
    .where("status", "published")
    .where_not_null("published_at")
    .where_contains_if("title", search)
    .order_by("published_at", "desc")
    .limit(20)
    .get()
)
```

Available clauses and reads:

- Select / joins / unions: `select`, `add_select`, `distinct`, `join`, `left_join`, `right_join`, `union`, `union_all`.
- Filters: `where`, `or_where`, `where_eq_if`, `where_contains`, `where_contains_if`, `where_full_text(columns, query, *, language="english")` (PostgreSQL `to_tsvector`/`plainto_tsquery` with SQLite `LIKE` fallback), `where_in`, `where_not_in` (a value list **or** a one-column subquery: `where_in("id", db.table("orders").select("user_id"))`), `where_null`, `where_not_null`, `where_between`, `where_exists`, `where_not_exists`, `where_json`, `where_date`, `where_raw`, `when`.
- Ordering / grouping / locking: `order_by`, `order_by_vector_distance(column, vector, *, metric="cosine")` (pgvector `"cosine"`, `"l2"`, or `"inner_product"` distance ordering on PostgreSQL), `latest`, `oldest`, `group_by`, `having`, `limit`, `without_limit`, `offset`, `lock_for_update`, `use_writer`.
- Execution: `get`, `first`, `sole`, `value`, `pluck`, `exists`, `exists_each(col, values)`, `count`, `sum`, `avg`, `min`, `max`, `chunk(size, fn)`, `cursor()`, `to_select(...)`.
- Writes: `insert`, `insert_many`, `upsert`, `update(data)`, `delete()`, `increment(col, amount=1, extra=None)` / `decrement(...)` (`amount` may be `int`, `float` or `Decimal`; the update is atomic `col = col + amount`, exact for decimals). All return the affected-row count.

How the builder treats a query:

- Raw SQL works wherever a column does: `where(raw("length(title)"), ">", 80)`, `order_by(raw("lower(name)"))` and `having(raw("count(*)"), ">", 1)`. `where_raw()` fragments are put in parentheses, so an `OR` in one can't escape your other conditions.
- `order_by()` and `having()` accept the name of a `raw("... as total")` column.
- `count()`, `sum()`, `avg()`, `min()`, `max()` and `exists()` cover the rows of distinct, grouped and union queries. `order_by()`, `limit()` and `offset()` on a union apply to the whole union.
- `update()`, `delete()`, `increment()` and `decrement()` raise `ValueError` on a query with a join, union, `limit()`, `offset()`, `group_by()`, `having()`, `distinct()` or a filter on another table. To change the first rows only, use `where_in("id", query.select("id").order_by("id").limit(100))`.
- `where_contains()`, `where_full_text()`, `ilike` and SQLAlchemy's `icontains()` ignore case for every letter. SQLite's own `lower()` and `LIKE` do so only for A to Z, so in raw SQL there use Karu's `karu_lower()`: `karu_lower(name) LIKE '%müller%'`. Only Karu's connections have that function, so don't use it in an index.
- On SQLite, datetimes with a time zone are stored and compared in UTC, also as parameters of raw SQL.

**Models and the query builder.** `db.table("posts")` works on the table, not on the model. So it also returns rows that `orm.SoftDeletes` marks as deleted, its `delete()` removes rows for good, its writes don't set `updated_at`, and it sends no model events. Add `.where_null("deleted_at")` and set `updated_at` yourself, or use a `select(Post)` or `update(Post)` in a [session](#sqlalchemy-sessions-dbsession), which do both.

### Decimals on SQLite

PostgreSQL has exact decimals. SQLite has only whole and floating point numbers, so Karu adds rules that give the same answers for amounts of **up to 15 digits**, before and after the decimal point together. Use PostgreSQL if you need longer ones.

- **Writing:** the query builder and models round to the scale of the column, half away from zero, as PostgreSQL does. An amount that is too large for the column, or has more digits than SQLite keeps, is refused. Text and other values that aren't numbers are refused, too.
- **Reading:** plain single-table reads of the query builder return `Decimal`, and so do `sum()`, `avg()`, `min()` and `max()`. Joins, `returning=` and raw SQL return the number that SQLite stores.
- **Calculating:** `increment()`, `decrement()`, and `+ - * / %`, `sum()`, `avg()` and `round()` on the decimal columns of a model are exact, so 0.10 + 0.2 equals 0.30. A sum with more than 15 digits raises an error if SQLite can't hold it. A result of `*` or `/` keeps about 15 digits until it is stored.
- **Raw SQL:** SQLite's own `price + 0.2` gives 0.30000000000000004. Karu's tables refuse to store that. Write `decimal_add(price, 0.2)` or `round(price + 0.2, 2)`. Karu's connections have `decimal_add`, `decimal_sub`, `decimal_mul`, `decimal_div`, `decimal_mod`, `decimal_round(value, places)`, `decimal_sum` and `decimal_avg`. Other programs that open the database file don't have them.

`cursor()` is an **async context manager** that yields an async iterator (it holds a streaming connection until the block exits):

```python
async with db.table("events").order_by("id").cursor() as rows:
    async for row in rows:
        ...
```

## Transactions & Sticky Replicas

- `async with db.transaction() as tx:` opens a transaction (nested calls use savepoints).
- On SQLite, `db.transaction()` takes the write lock when it opens (`BEGIN IMMEDIATE`), so concurrent transactions wait for each other instead of failing with `database is locked`. Keep slow work, such as HTTP calls, outside the block, and don't write through `karu.task` helpers inside it: they use another connection, which can't get the lock.
- `tx.after_commit(fn)` (also used by after-commit event listeners and queued jobs) defers `fn` until the outermost transaction commits; callbacks registered inside a rolled-back savepoint are discarded. The committed connection is returned to the pool **before** commit observers and `after_commit` callbacks run, so a callback that queries the database checks out a fresh connection (it runs outside any transaction) and cannot deadlock a saturated pool. If a callback fails, the others still run and the error is raised afterwards (several as an `ExceptionGroup`); the data is committed either way.
- When `DB_READ_URLS` are configured and `sticky=True` (default), writes pin subsequent reads in the same unit/transaction to the primary writer to prevent read-after-write lag. Call `.use_writer()` on any query, `db.writer()` to force the primary explicitly, or `db.use_writer()` to pin all subsequent reads in the active `UnitScope` to the primary writer (also used by `PreventStaleDatabaseReads`).
- Raw SQL uses bound parameters via `db.select(sql, params)`, `db.select_first(sql, params)`, `db.scalar(sql, params)`, `db.exec(sql, params)`, or `karu.db.raw(sql, params)` inside query-builder expressions. Identifiers passed to query builders are checked with `validate_identifier()`.

## SQLAlchemy Sessions (`db.session()`)

`db.session()` opens a SQLAlchemy `AsyncSession` for classes that you mapped with SQLAlchemy's ORM. One block is one transaction: it is committed when the block ends, and rolled back when the block raises.

```python
from datetime import datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import db
from karu.orm import UtcDateTime


class Base(DeclarativeBase):
    pass


class Reminder(Base):
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    due_at: Mapped[datetime] = mapped_column(UtcDateTime)


async def postpone(reminder_id: int, due_at: datetime) -> Reminder:
    async with db.session() as session:
        reminder = await session.get_one(Reminder, reminder_id)
        reminder.due_at = due_at
    return reminder
```

- A session joins the open `db.transaction()` or `db.session()` as a savepoint. If it fails, only its own changes are undone.
- The query builder uses the same transaction inside the block. Call `await session.flush()` first if it must see changes that the session has not sent yet.
- Loaded values stay readable after the block.
- The database's errors are Karu's, such as `UniqueViolationError` for a duplicate. When `get_one()` or `one()` finds nothing, SQLAlchemy raises `NoResultFound`, which becomes `NotFoundError` (a 404 page) if it leaves the block. A `UniqueViolationError` or `ForeignKeyViolationError` nobody catches answers `409`, and a `NulCharacterError`, for a text that PostgreSQL can't store, answers `400`. Neither is reported; other database errors answer `500`.
- To carry on after a failed statement, put it in `async with session.begin_nested():`. If that block raises, its query builder changes and `after_commit` callbacks are dropped too. Catch the error outside that block: after a failed flush, the block refuses more work.
- `await session.rollback()` undoes the whole block, query builder changes included. Leave the block after it.
- Query listeners, tracing and sticky reads cover sessions too.
- Use `UtcDateTime` for the columns that `timestamp_tz()` and `timestamps_tz()` create. It stores dates as the query builder does, always returns UTC, and refuses a date without a time zone, or one outside the years 1 to 9999 in UTC. Adding a `timedelta` to such a column works on PostgreSQL only. SQLAlchemy's own `DateTime` drops the time zone on SQLite.

`db.session(read_only=True)` is for blocks that only read. The database refuses every change that the session sends, raw SQL included. When no transaction is open, the session reads from a replica if you have one, and on SQLite it doesn't take the write lock, so reads don't wait for a writer. The query builder doesn't share its connection then. Inside an open transaction (so also in tests with `RefreshDatabase`), or with an in-memory SQLite database, it does share it, and can't write in the block either.

## Two Requests at Once

Code that reads a row, decides, and then writes is not safe by itself. On PostgreSQL two requests can both read `stock == 1`, and both sell the last item:

```python
async with db.session() as session:
    product = await session.get_one(Product, product_id)
    if product.stock > 0:
        product.stock -= 1  # WRONG: the other request has read the same number
```

On SQLite this block is safe, because a session that can write takes the write lock when it opens. Don't count on that if the app may move to PostgreSQL.

**Let the database decide.** Put the condition into the write, and look at how many rows it changed. This works on every database and waits for nobody longer than the write itself:

```python
from karu import db


async def take_one(product_id: int) -> bool:
    """Take one item, or return False when none is left."""
    query = db.table("products").where("id", product_id).where("stock", ">", 0)
    return await query.decrement("stock") == 1
```

**Or lock the row**, when the decision needs more than a condition in SQL. `with_for_update=True` makes the next request wait at its read until this block ends. SQLite ignores it, and needs no row lock:

```python
from karu import db

from app.models import Product


async def take(product_id: int, amount: int) -> bool:
    async with db.session() as session:
        product = await session.get_one(Product, product_id, with_for_update=True)
        if product.stock < amount:
            return False
        product.stock -= amount
    return True
```

In a query, use `select(...).with_for_update()`, or `.lock_for_update()` on the query builder. Lock rows in the same order everywhere, such as by `id`, or two requests can end up waiting for each other. Keep slow work, such as HTTP calls, outside the block.

- **A row that must exist only once** (one order for a cart, one vote for a user) needs a unique index, because there is no row to lock before the first one is written. The second write raises `UniqueViolationError`, which answers `409` if nobody catches it.
- **Work that is more than a database change**, such as a call to a payment service, needs a [cache lock](async-and-operations.md) (`app.cache.lock`), with a cache store that all processes share.

**Two people who edit the same record.** Minutes can pass between opening a form and sending it, and days if it [waits for a connection](pwa.md#forms-that-wait-for-a-connection). The later one then replaces what the other has saved. If that matters, count the versions of the record. SQLAlchemy does it with a column of the model, `NOT NULL` with a default of `1` in the migration:

```python
from sqlalchemy.orm import Mapped, mapped_column

from karu import orm


class Visit(orm.Uuid7Key, Base):
    __tablename__ = "visits"

    notes: Mapped[str]
    version: Mapped[int] = mapped_column(init=False)

    __mapper_args__ = {"version_id_col": version}
```

It goes up when you load a visit and change it. An `update()` in the database, with `db.table()` or `sqlalchemy.update()`, has to raise it itself. Send the version with the form:

```html
<input type="hidden" name="version" value="{{ visit.version if error('version') else old('version', visit.version) }}">
{% if error("version") %}<p role="alert">{{ error("version") }} Saved now: {{ visit.notes }}</p>{% endif %}
```

After an error in another field, this keeps the version that the person began with. They take on the new one only after they have been told about it. Compare it before you save:

```python
from uuid import UUID

from pydantic import BaseModel

from karu import db
from karu.validation import ValidationError

from app.models import Visit


class EditVisit(BaseModel):
    notes: str
    version: int


async def update_visit(visit_id: UUID, form: EditVisit) -> None:
    async with db.session() as session:
        visit = await session.get_one(Visit, visit_id, with_for_update=True)
        if visit.version != form.version:
            message = "Somebody else has changed this visit. Compare it with yours, then save."
            raise ValidationError({"version": [message]}, old_input=form.model_dump())
        visit.notes = form.notes
```

The person gets back to the form with what they typed, the message and what is saved now, and a second click saves theirs. Lock the record as here wherever you change it. Otherwise the later of two changes at the same moment fails with SQLAlchemy's `StaleDataError`.

A form that has waited is refused with the same message, and what was typed stays in the list on the device. "Correct" then opens the page of the record as it is now, without filling in the form, because it is for another version. There, the person takes over from the list what they still want, saves, and deletes the old entry. A page that is still open has to be loaded again first.

**Test it outside `RefreshDatabase`.** That keeps everything on one connection, so the two requests take turns and the unsafe code passes. Use a real database, and give each attempt its own scope:

```python
import asyncio

from karu.testing import TestClient, require_postgres

from app.actions.take_one import take_one
from app.bootstrap import create_options
from app.database.factories.product_factory import ProductFactory


async def test_the_last_item_is_sold_once() -> None:
    env = {"DB_URL": require_postgres("postgresql://karu:karu@127.0.0.1:5432/shop_test")}
    async with TestClient(create_options(), env=env) as client:
        await client.command().run("migrate:fresh", "--force")
        async with client.scope():
            product = await ProductFactory().create(stock=1)

        async def attempt() -> bool:
            async with client.scope():
                return await take_one(product.id)

        assert sorted(await asyncio.gather(attempt(), attempt())) == [False, True]
```

## Schema Builder (`karu.schema`)

Define portable DDL with `Schema` (or the `schema` helper) and `Blueprint`:

```python
from karu.schema import Blueprint, Schema


async def up(s: Schema) -> None:
    def define(t: Blueprint) -> None:
        t.id()
        t.string("title", 200)
        t.text("body")
        t.foreign_id("author_id")
        t.foreign("author_id", "users", on_delete="cascade")
        t.timestamps_tz()
        t.soft_deletes_tz()
        t.index(["author_id", "created_at"])

    await s.create("posts", define)
```

`Blueprint.primary`, `unique` and `index` all accept either one column, several varargs (`t.unique("club_id", "user_id")`) or a list (`t.unique(["club_id", "user_id"])`). Several columns make one rule over all of them. To name the rule, pass `name=`.

`Blueprint` column and constraint helpers:

- Keys & integers: `id`, `uuid`, `ulid`, `integer`, `big_integer`, `small_integer`, `foreign_id`.
- Text & numbers: `string(name, length=255)`, `text`, `boolean`, `float_`, `decimal(name, precision=10, scale=2)`.
- Dates: `date`, `time` (time of day; reads back as `datetime.time`), `datetime`, `timestamp`, `timestamp_tz`, `timestamps`, `timestamps_tz`, `soft_deletes`, `soft_deletes_tz`.
- Structured & binary: `json`, `jsonb`, `binary`, `vector(name, dimensions)`.
- Constraints & alters: `primary`, `index(..., unique=False, where=None, online=False)`, `unique`, `foreign(..., on_delete=None, on_update=None)`, `check(sql, name=None)`, `drop_column`, `rename_column`, `drop_index`, `drop_unique`, `drop_foreign`.

A rule without a name is called `uq_<table>_<columns>`, `idx_<table>_<columns>` or `fk_<table>_<columns>`. `drop_unique()`, `drop_index()` and `drop_foreign()` take that name. `Schema.unique_constraints(table)`, `indexes(table)` and `foreign_keys(table)` list what a table has.

On SQLite, adding and renaming columns uses SQLite's own `ALTER TABLE`. Other changes, such as dropping a column or adding a constraint, rebuild the table with Alembic's `batch_alter_table` and keep its indexes, triggers, checks and generated columns. A migration on SQLite runs with foreign keys off and checks them before it commits, so a rebuild can't delete rows that reference the table. If the database already had rows with a missing parent, the migration fails only when it ends with more of them. For the same reason `ON DELETE CASCADE` doesn't run inside a migration: delete the child rows yourself, or the migration fails and is undone. Outside migrations, use `async with schema.transaction():` for the same behaviour; inside a plain `db.transaction()`, rebuilding a table that others reference is refused. Dropping a column also drops the indexes and checks that use it, on both databases. A table with a `COLLATE` clause can't be rebuilt, because the clause would be lost. Use `Schema.alter(table, fn)` and `ColumnDef.change()` to alter existing column types, nullability, or defaults.

**Unique among rows that aren't deleted.** With soft deletes, a deleted row keeps its slug, so `t.string("slug").unique()` refuses a new row with the same one. Use a partial index instead, on both databases: `t.index("slug", unique=True, where="deleted_at IS NULL")`. The validation rule then needs the same condition: `Unique(Post, where={"deleted_at": None})`. `upsert()` can't find an existing row by such an index, and raises an error.

**Changing a type** never loses a value without an error. If a value doesn't fit the new type, the migration stops and the table stays as it was. SQLite converts text that is exactly a number, date, time or JSON, and PostgreSQL asks how to convert text. Say it with `using=`, which takes the SQL for the new value and works on both:

```python
await s.alter(
    "products",
    lambda t: t.decimal("price").change(using="CAST(replace(price, ' EUR', '') AS NUMERIC)"),
)
```

What `using=` gives must fit the new type, too. But `CAST` in SQLite itself turns `'abc'` into 0, so look at the values first. Decimals are rounded to the new scale on both databases, and a number with a fraction doesn't become an integer on SQLite.

`schema.without_foreign_key_constraints()` runs its block in one transaction.

Foreign keys are named `fk_<table>_<column>`, which is the name `drop_foreign()` takes (Karu shortens it when it has more than 63 characters). `t.foreign_id("category_id").constrained()` references the plural table, `categories`.

**SQLite checks the types of new columns.** SQLite stores any value in any column. So `integer`, `boolean`, `float_` and `decimal` columns, and the other integer columns, get a `CHECK` rule that refuses a value of another type, also from raw SQL. A `string` column gets one that refuses a longer text, as PostgreSQL does; only PostgreSQL cuts spaces at the end to make a text fit. The rule is called `karu_<column>_is_<type>`, and `change()` replaces it. Tables made before Karu 0.0.1, and `string` columns made before 0.0.10, have no such rules: see [below](#correcting-values-stored-on-sqlite).

**The id of a deleted row isn't given again.** `t.id()` counts on, also after the newest row was deleted, so a link, a job or a stored id never points to a later row. PostgreSQL always does this. On SQLite, some tables give the id of a deleted last row to the next one: those made before Karu 0.0.8, also when they come from a dump of that time, and those whose integer key was made without `t.id()` or is also a foreign key. An upgrade doesn't change them. Declare the id again in a migration to change that from then on: `await s.alter("posts", lambda t: t.id().change())`.

Schema dumps are supported via `dump_schema`, `load_schema_dump`, and `parse_dump_migrations`. A SQLite dump holds everything in the database. A PostgreSQL dump holds tables and indexes, but not views, triggers or functions; use `pg_dump` for those. For raw tables without a custom `id` primary key column, pass `pk="code"` (or `pk=None` for keyless tables) to `Factory.for_table(table, definition, pk=...)`.

## Forward-Only Migrations (`karu.migrate`)

Karu migrations are **forward-only** (`Migration` defines `name` and `up(schema)`; there is no `down()`). Register `Migration` instances on `Options(migrations=[...])` or via `registrar.migrations(...)`.

```python
from karu.migrate import Migration
from karu.schema import Schema


async def up(s: Schema) -> None:
    await s.create("posts", lambda t: (t.id(), t.string("title"), t.timestamps_tz()))


migration = Migration(name="m20260101_create_posts", up=up)
```

There is no `down()` on purpose: undoing a change to a table that is in use rarely brings its data back. Karu doesn't write migrations from your models either, so change both. To undo a migration that already ran, write a new one that reverses it. While you develop, change the migration and run `migrate:fresh`, which deletes all data.

### Repairing rules made on one column

Before 0.0.1, Karu read `t.unique("article_id", "locale")` as a rule on `article_id` alone with the name `locale`, and `t.index("a", "b")` in the same way. A list (`t.unique(["a", "b"])`) was read correctly. New databases get the right rule from the same migration, but a database that already ran it keeps the wrong one. `migrate` warns about such rules, and `migrate:check` lists them. Repair them in a new migration that leaves correct databases alone:

```python
from karu.schema import Schema


async def up(s: Schema) -> None:
    rules = await s.unique_constraints("translations") + await s.indexes("translations")
    if any(rule["name"] == "locale" for rule in rules):
        await s.alter(
            "translations",
            lambda t: (t.drop_unique("locale"), t.unique("article_id", "locale")),
        )
```

For `index`, use `drop_index("b")` and `index("a", "b")`.

- PostgreSQL merges the unique rules that a new table has on the same column. So after `t.string("tenant").unique()`, `t.unique("tenant", "email")` and `t.unique("tenant", "slug")` before 0.0.1, only one rule on `tenant` exists. When you drop it, add all the rules that you meant.
- Look at every `unique()` and `index()` with several names in your migrations, too: the check goes by the name of a column, so it misses a rule if that column was renamed or dropped later.
- If the app has a schema dump, run `schema:dump` again after the repair. A dump made before 0.0.1 contains the wrong rule, and `migrate:fresh` loads it.

### Correcting values stored on SQLite

Before 0.0.1, Karu let SQLite store `abc` in a decimal or integer column, and 0.1 + 0.2 as 0.30000000000000004. Before 0.0.10 it stored a text of any length in a `string` column. An upgrade changes no stored values. `migrate:check` counts the values that don't fit their column. Look at them first:

```sql
SELECT id, price FROM orders WHERE typeof(price) = 'text' OR price <> round(price, 2);
```

Then declare the column again in a migration. `change()` rounds the numbers, as on PostgreSQL, stops at a text that is too long, and adds the rule, so that SQLite refuses such values from now on:

```python
from karu.schema import Schema


async def up(s: Schema) -> None:
    await s.db.exec("UPDATE orders SET price = NULL WHERE price = ''")  # what fits your app
    await s.alter("orders", lambda t: t.decimal("price", 10, 2).nullable().change())
```

Decide yourself what a text value should become. Until then, `sum()` and `avg()` of the column raise an error. `change()` on a column that still has a text value fails, and leaves the table as it was.

Console commands (registered by `default_commands()` when `sqlalchemy` is installed):

| Command | Flags / Args | Purpose |
| --- | --- | --- |
| `migrate` | — | Run pending database migrations |
| `migrate:status` | `[--json]` | Show the status of each migration (optionally as JSON) |
| `migrate:check` | — | Find rules that an earlier version of Karu made wrongly, a jobs table with its old index, and on SQLite values that don't fit the type of their column; exits with 1 if there are any |
| `migrate:fresh` | `[--force]` | Drop all tables and re-run all migrations (in `production` it asks first; without a TTY it refuses unless `--force`) |
| `make:migration` | `<name> [--dir=<path>]` | Create a timestamped `m<ts>_<snake>` migration (`create_<table>` / `add_<col>_to_<table>` stubs) and append it to `MIGRATIONS` in `app/database/migrations/__init__.py` |
| `schema:dump` | `[--stdout] [--output=<path>]` | Dump database schema DDL to stdout or a file (default `app/database/schema/schema.sql`, or `database/schema.sql` when the app has no `app/database/`) |

To run registered seeders (`seeder(name, fn)` passes `db` positionally as `fn(db)`), use `db:seed` (not `seed`) — see [Models and Factories](models-and-factories.md#seeders-karuseed).

> **Built-in driver tables:** `make:migration` writes the migration of one of Karu's own tables when it is named after the function that makes it and gets no fields: `create_queue_tables`, `create_cache_tables`, `create_sessions_table`, `create_notifications_table` (which `make:notification` also adds), `create_features_table`, `create_workflow_tables`, `create_conversation_tables`, `create_push_subscriptions_table`, `create_search_documents_table` and `create_pgvector_documents_table`. When using `CACHE_DRIVER=database` or database-backed queues, create their tables inside a migration by calling `await create_cache_tables(schema)` (from `karu.cache`, creating `cache` and `cache_locks`) and/or `await create_queue_tables(schema)` (from `karu.queue`, creating `jobs`, `failed_jobs`, and `job_batches`). Calling `create_queue_tables(schema)` again in a later migration, with the same table names, gives a jobs table from Karu 0.0.9 or older its new indexes.

`app.commands` contains only explicitly registered commands; `Console(app=app, commands=app.commands)` merges `default_commands()` automatically.
