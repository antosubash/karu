---
name: database-and-models
description: Use karu.db, karu.schema, forward-only karu.migrate, @model.dataclass models, relations, pagination, factories, seeders, and RefreshDatabase.
---

# Database and Models (`v0.2.0`)

Locate the bundled guides for full details:

```bash
uv run python -c "from karu.docs import docs_dir; print(docs_dir())"
```

Read `database-and-migrations.md` and `models-and-factories.md` inside `docs_dir()`. Requires `karu[sqlite]` or `karu[postgres]`.

## `karu.db` (SQLAlchemy Core, Never ORM)

- Open explicitly via `open_db(DatabaseConfig(...))` or let `app.db` create it from `DB_URL` / `DB_READ_URLS` / `DB_STICKY` (`True` by default).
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


migration = Migration(name="m20260101_create_posts", up=up)
```

On SQLite, alterations use local Alembic `Operations` and `batch_alter_table` rebuilds (never global `alembic.op`). Run `migrate`, `migrate:status`, `migrate:fresh --force`, `make:migration <name>`, and `schema:dump`.

## `@model.dataclass` ORM (`karu.model`)

Models are plain dataclasses decorated with `@model.dataclass(table="...")` (optionally subclassing `model.Model` for loaded-relation and connection helpers):

- Column helpers: `pk`, `ulid_pk`, `uuid7_pk`, `Column`, `hidden`, `encrypted`, `json_col`, `pivot`, `created_at_col`, `updated_at_col`, `soft_delete_col`.
- CRUD helpers: `query(Model)`, `find`, `find_or_fail`, `fresh`, `refresh`, `create`, `save`, `update`, `upsert`, `insert_many`, `first_or_create`, `update_or_create`, `update_or_insert`, `replicate`, `delete`, `restore`.
- Bulk writes on `ModelQuery` (no model events): `update({...})`, `delete()` (soft when configured), `force_delete()`, `restore()`, `increment/decrement(field, amount)` (`Decimal` ok).
- `model.key(instance) -> int` gives a saved model's PK without `int | None` (`model.key(doc, str)` for string keys).
- `model.encrypted()` columns hold strings; annotate `SecretStr` / `Encrypted[str]` to read back a redacted wrapper (other value types raise `TypeError`).
- Soft deletes exclude trashed rows automatically unless `.with_trashed()` or `.only_trashed()` is chained on `ModelQuery`.
- Lifecycle events: `Creating`, `Created`, `Updating`, `Updated`, `Saving`, `Saved`, `Deleting`, `Deleted`, `Restoring`, `Restored` (suppress with `muted()`).

### All 10 Relationships & Eager Loading

1. `BelongsTo`
2. `HasOne`
3. `HasMany`
4. `BelongsToMany`
5. `HasOneOfMany`
6. `HasOneThrough`
7. `HasManyThrough`
8. `MorphTo`
9. `MorphMany`
10. `MorphToMany`

Register polymorphic aliases via `Options(morphs={"post": Post, "video": Video})` or `registrar.morphs(...)`. Declare relations as `Annotated[...]` dataclass fields (never `ClassVar[Rel]`), with `from __future__ import annotations` for forward/self references (or `target="Page"` / `target=lambda: Page`):

```python
parent: Annotated[Page | None, model.BelongsTo(foreign_key="parent_id")] = field(
    default=None, init=False, repr=False
)
children: Annotated[list[Page], model.HasMany(foreign_key="parent_id")] = field(
    default_factory=list, init=False, repr=False
)
tags: Annotated[list[Tag], model.BelongsToMany(table="page_tag")] = field(
    default_factory=list, init=False, repr=False
)
```

Load relations explicitly with `load`, `load_where`, `load_many`, `load_many_where`, `load_missing`, `related`, and `resolve_relation`. Manage M2M links with `attach`, `attach_missing`, `detach`, `sync`, `toggle`, `create_related`, and `update_join_row`.

## Pagination, Factories, Seeders & `RefreshDatabase`

- **`karu.pagination`:** `Paginator` (`.paginate()`), `SimplePaginator` (`.simple_paginate()`), `CursorPaginator` / `Cursor` (`.cursor_paginate()`), and `ScrollMetadata`. They serialize as their `to_dict()` (`items`, `total`, `per_page`, `current_page`, `last_page`, `from`, `to`, ... — see `models-and-factories.md`).
- **`karu.factory`:** `Factory.for_model(User, lambda f: {"name": f.name(), "email": f.email()}).unique("email")` (optional `karu[testing]` extra for Faker).
- **`karu.seed`:** `Seeder`, `FunctionSeeder`, `UserSeeder = seeder("users", seed_users)` where `async def seed_users(db): ...` receives `db` positionally, registered on `Options(seeders=[...])` and executed via `db:seed [--force] [--seeder=<name>] [--mute-events]`.
- **`RefreshDatabase`:** Use `async with client.refresh_database(seed=False, statement_savepoints=True):` in tests to migrate once, optionally seed once via `seed_once()`, strip replicas, and roll back via savepoints on teardown.
