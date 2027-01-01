---
name: database-and-models
description: Use karu.db, karu.schema, forward-only karu.migrate, SQLAlchemy models with karu.orm, relations, pagination, factories, seeders, and RefreshDatabase.
---

# Database and Models

Locate the bundled guides for full details:

```bash
uv run python main.py docs:search "query builder"
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `database-and-migrations.md` and `models-and-factories.md` inside `docs_dir()` (`karu.docs`). Requires `karu[sqlite]` or `karu[postgres]`.

## `karu.db` (query builder and raw SQL)

- Open explicitly via `open_db(DatabaseConfig(...))` or let `app.db` create it from `DB_URL` / `DB_READ_URLS` (sticky write pinning enabled by default via `DatabaseConfig(sticky=True)`).
- Query builder (`db.table("posts")`) is **immutable** — every chained method returns a new query (`select`, `where`, `or_where`, `where_eq_if`, `where_contains_if`, `where_full_text`, `where_in` (values or a one-column subquery), `where_null`, `where_not_null`, `where_between`, `where_exists`, `where_json`, `where_date`, `order_by`, `order_by_vector_distance`, `latest`, `oldest`, `group_by`, `having`, `limit`, `offset`, `lock_for_update`, `use_writer`, `get`, `first`, `sole`, `value`, `pluck`, `exists`, `count`, `sum`, `avg`, `min`, `max`, `chunk`, `cursor` — an async context manager: `async with q.cursor() as rows: async for row in rows`).
- Transactions: `async with db.transaction() as tx:` (nested calls use savepoints). Sticky replica routing pins subsequent reads after writes to the primary; call `.use_writer()` or `karu.db.writer()` to force primary explicitly.
- Raw SQL must pass bound parameters via `db.select(sql, params)`, `db.select_first(sql, params)`, `db.scalar(sql, params)`, `db.exec(sql, params)`, or `karu.db.raw(sql, params)` inside query-builder expressions.

## `karu.schema` and Forward-Only `karu.migrate`

Migrations are **forward-only** (`Migration(name=..., up=...)` — no `down()`). Register `Migration` instances on `Options(migrations=[...])` or `registrar.migrations(...)`.

```python
from karu.migrate import Migration
from karu.schema import Blueprint, Schema


async def up(s: Schema) -> None:
    def define(t: Blueprint) -> None:
        t.id()
        t.string("title", 200)
        t.foreign_id("author_id")
        t.foreign("author_id", "users", on_delete="cascade")
        t.timestamps_tz()
        t.soft_deletes_tz()

    await s.create("posts", define)


MIGRATION = Migration(name="m20260101000000_create_posts", up=up)
```

On SQLite, alterations use local Alembic `Operations` and `batch_alter_table` rebuilds (never global `alembic.op`). Run `migrate`, `migrate:status`, `migrate:check`, `migrate:fresh --force`, `make:migration <name>`, and `schema:dump`.

## Models (`karu.orm`)

Models are SQLAlchemy 2.1 models. The base class is in `app/models/base.py` (`class Base(orm.Model, DeclarativeBase)`).

```python
import sqlalchemy as sa
from app.models.base import Base
from karu import orm
from sqlalchemy.orm import Mapped, mapped_column, relationship


class Post(orm.Timestamps, orm.SoftDeletes, Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    author_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"))
    comments: Mapped[list["Comment"]] = relationship(init=False)
```

- Sessions: `async with db.session() as session:` commits at the end of the block and rolls back on an error. `db.session(read_only=True)` refuses writes. A session shares the transaction of an open `db.transaction()`.
- Two requests can change one row at once: never read, decide and write without a condition in the write or `with_for_update=True`. See "Two Requests at Once" in `database-and-migrations.md`.
- Models take keywords only. Put `init=False` on keys the database makes and on relations.
- Relations are never loaded by themselves: add `options=[selectinload(Post.comments)]` to the query. Reading an unloaded one raises.
- Hidden from output: `mapped_column(info=orm.HIDDEN)`. Encrypted: `orm.EncryptedText`. JSON: `orm.Json`. Dates: `orm.UtcDateTime`. Time of day: `orm.TimeOfDay`. Decimals: `orm.Numeric(10, 2)`.
- Soft-deleted rows are left out; add `.execution_options(with_trashed=True)` to see them. `session.delete()` soft deletes, and `await orm.force_delete(session, post)` removes the row.
- Events: listen for `Creating`, `Created`, `Updating`, ... in `karu.orm`, or define `before_create`, `after_save`, ... on the model. `orm.muted()` turns them off.
- Lists: `await orm.paginate(session, query, page=1, per_page=15)`, `orm.simple_paginate`, `orm.cursor_paginate(session, query, cursor=request.query_params.get("cursor"))` (without `cursor=`, the request's `?cursor=` is ignored and every call returns the first page). Route binding: `await orm.from_route(session, Post, request)`.
- There is no relation to several kinds of model at once. Use one foreign key or link table per kind.

## Pagination, Factories, Seeders & `RefreshDatabase`

- **`karu.pagination`:** `Paginator`, `SimplePaginator`, `CursorPaginator` / `Cursor` (from `orm.paginate` and friends, or the same methods on `db.table(...)`), and `ScrollMetadata`. They serialize as their `to_dict()` (`items`, `total`, `per_page`, `current_page`, `last_page`, `from`, `to`, ... — see `models-and-factories.md`).
- **`karu.factory`:** `Factory.for_model(User, lambda f: {"name": f.name(), "email": f.email()}).unique("email")` (optional `karu[testing]` extra for Faker).
- **`karu.seed`:** `Seeder`, `FunctionSeeder`, `UserSeeder = seeder("users", seed_users)` where `async def seed_users(db): ...` receives `db` positionally, registered on `Options(seeders=[...])` and executed via `db:seed [--force] [--seeder=<name>] [--mute-events]`.
- **`RefreshDatabase`:** Use `async with client.refresh_database(seed=False, statement_savepoints=True):` in tests to migrate once, optionally seed once via `seed_once()`, strip replicas, and roll back via savepoints on teardown.
