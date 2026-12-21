# Models and Factories

Karu models are plain `@dataclass` classes decorated with `@model.dataclass` (optionally inheriting from `model.Model` for loaded-relation and connection helpers). There is no SQLAlchemy ORM session or identity map.

## Defining Models (`karu.model`)

```python
from dataclasses import field
from datetime import datetime
from typing import Annotated

from karu import model


@model.dataclass(table="posts")
class Post(model.Model):
    author_id: int
    title: str
    body: str
    id: Annotated[int | None, model.pk()] = None
    secret_note: Annotated[str | None, model.hidden()] = None
    meta: Annotated[dict[str, object], model.json_col()] = field(default_factory=dict)
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
```

Column & primary-key helpers in `karu.model`:

- `pk`, `ulid_pk`, `uuid7_pk`
- `Column`, `hidden`, `encrypted`, `json_col`, `pivot`
- `created_at_col`, `updated_at_col`, `soft_delete_col`
- Metadata: `ModelSpec`, `model_spec`

## CRUD and `ModelQuery`

Top-level CRUD helpers in `karu.model` (pass `db=db` as a keyword argument):

- Read: `query(Post, db=db)`, `find`, `find_or_fail`, `fresh`, `refresh`, `record_exists`, `unique_exists`, `aggregate`, `from_route`, `is_same`.
- Write: `create(Post, {"title": "..."}, db=db)` (dict payload; fields you omit take their dataclass `default` / `default_factory`, exactly like constructing the instance — primary keys and managed timestamps are filled by Karu), `save(post_instance, db=db)` (dataclass instance), `update`, `upsert`, `insert_many`, `first_or_create`, `update_or_create`, `update_or_insert`, `replicate`, `dehydrate_insert`, `dehydrate_update`, `hydrate_row`.
- Soft deletes & removal: `delete(instance, force=False, db=db)`, `restore` (soft-deleted models are excluded automatically unless `.with_trashed()` or `.only_trashed()` is called on `ModelQuery`; pass `force=True` to `delete()` to permanently remove a soft-delete record).

`ModelQuery` methods include:

- Filters & scopes: `where`, `or_where`, `where_eq_if`, `where_contains`, `where_contains_if`, `where_in`, `where_not_in`, `where_null`, `where_not_null`, `where_between`, `where_date`, `where_json`, `when`, `scope`, `with_trashed`, `only_trashed`.
- Ordering & locking: `order_by`, `latest`, `oldest`, `limit`, `without_limit`, `offset`, `lock_for_update`, `use_writer`.
- Execution: `get`, `first`, `first_or_fail`, `sole`, `find`, `find_or_fail`, `count`, `exists`, `pluck`, `value`, `sum`, `avg`, `min`, `max`, `chunk`, `cursor`.
- Relations (all return the same typed `ModelQuery[M]`): `with_(*rels)`, `with_where`, `with_required`, `has`, `has_where`, `doesnt_have`, `has_count_where(rel, op, n)`, `where_belongs_to`, and aggregates `with_count(rel, as_=None)`, `with_sum/avg/min/max(rel, col)`, `with_exists`. Aggregate values are read per row with `model.aggregate(row, "comments_count")` (default alias `<rel>_count`, or the `as_=` name); they are not attributes on the model.
- Pagination: `paginate(page=1, per_page=15)`, `simple_paginate(page=1, per_page=15)`, `cursor_paginate(order_column=None, direction="asc", cursor=None, per_page=15)`.

## Model Lifecycle Events

Lifecycle events exported by `karu.model`:

- `Creating`, `Created`
- `Updating`, `Updated`
- `Saving`, `Saved`
- `Deleting`, `Deleted`
- `Restoring`, `Restored`

Use `muted()` / `is_muted()` to suppress model events (for example during seeding).

The events are generic (`Created(model)` for every model): to react to one model, filter with `isinstance(event.model, Account)` in the listener or define `after_create()`-style hook methods on the model. Bulk writes (`insert_many`, `upsert`, `db.table(...)`) fire no events. See "Model lifecycle events" in `async-and-operations.md`.

## All 10 Relationship Types & Eager Loading

Karu exports all 10 relationship descriptors in `karu.model`:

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

Register polymorphic type aliases on `Options(morphs={"post": Post, "video": Video})` or via `registrar.morphs(...)`. The `App` attaches its morph map to `app.db`, so `model.query(Comment, db=app.db).with_("commentable")` resolves aliases even outside an active `UnitScope`; pass `morphs=` explicitly to override.

Declare relationships as `Annotated[...]` dataclass fields (never `ClassVar[Rel]` or bare class attributes, which raise `TypeError` at decoration time). Forward references and self-referential models work with `from __future__ import annotations`; you may also pass `target="Page"` or `target=lambda: Page` explicitly. Relation targets imported only under `if TYPE_CHECKING:` (to avoid import cycles) are resolved lazily at first use by class name among the loaded Karu models (the owner's package wins); the related module must be imported somewhere before the relation is used, otherwise a clear `ValueError` names the field. Ambiguous names raise and ask for `target=`:

```python
from __future__ import annotations

from dataclasses import field
from typing import Annotated

from karu import model


@model.dataclass(table="pages")
class Page(model.Model):
    id: Annotated[int | None, model.pk()] = None
    workspace_id: int
    parent_id: int | None = None
    workspace: Annotated[Workspace | None, model.BelongsTo(foreign_key="workspace_id")] = field(
        default=None, init=False, repr=False
    )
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

Eager loading and relation helpers:

- Load: `load`, `load_where`, `load_many`, `load_many_where`, `load_missing`, `related`, `resolve_relation`.
- Many-to-many / write helpers (all `async`, keyword-only `relation=` / `db=`; `relation` is optional when the parent has a single matching relation):
  - `attach(parent, ids_or_models, *, pivot=None, relation=None, db=None) -> int` — e.g. `await model.attach(user, [club.id], pivot={"role": "admin"}, relation="clubs")`; `attach_missing` skips already-attached ids.
  - `detach(parent, ids_or_models=None, *, relation=None)` (all when `None`), `sync(parent, ids, *, detaching=True, relation=None)`, `toggle(parent, ids, *, relation=None)`, `update_join_row(parent, target_id_or_model, pivot_data, *, relation=None)`.
  - `create_related(parent, TargetCls, data, *, relation=None, db=None)` takes the target **class** (not the relation name) and a mapping, e.g. `await model.create_related(book, Review, {"body": "ok"})`; for `MorphMany` it writes the morph alias.

## Pagination (`karu.pagination`)

`karu.pagination` exports:

- `Paginator` (offset pagination with total count)
- `SimplePaginator` (offset pagination without `COUNT(*)`)
- `CursorPaginator` and `Cursor` (keyset pagination)
- `ScrollMetadata` (used with Inertia `scroll()` props)
- Query helpers: `paginate_query`, `simple_paginate_query`, `cursor_paginate_query`

## Factories (`karu.factory`)

`Factory` (optional `karu[testing]` extra for Faker) builds and persists test models with deterministic sequences/states:

```python
from karu.factory import Factory

user_factory = Factory.for_model(User, lambda f: {"name": f.name(), "email": f.email()}).unique(
    "email"
)
user = await user_factory.create()
```

`Factory[M].make()` / `create()` are typed to return `M`; for counted factories use `make_many()` / `create_many()` (always `list[M]`); calling `make()` / `create()` after `count(n)` still returns a list but emits a `DeprecationWarning` and will be removed. Subclass as `class UserFactory(Factory[User])`.

Chaining methods (`count`, `state`, `sequence`, `with_seed`, `unique`, `for_parent`, `has`) return `Self`, so helper methods on a `Factory` subclass stay typed across chains (`UserFactory().admin().count(3)`).

## Seeders (`karu.seed`)

Define seeders with `Seeder`, `FunctionSeeder`, or `seeder(name, fn)` (where `fn` receives `db` positionally: `async def seed_users(db: DB) -> None: ...`, wrapped via `UserSeeder = seeder("users", seed_users)`), register them on `Options(seeders=[...])` (or `registrar.seeders(...)`), and run them via `SeedRunner` or the `db:seed` command:

- `db:seed [--force] [--seeder=<name> | --class=<name>] [--mute-events]`

## Testing with `RefreshDatabase`

Wrap database tests in `RefreshDatabase` (from `karu.testing` or `client.refresh_database(seed=False, statement_savepoints=True)`): it runs migrations once, optionally seeds once via `seed_once()`, strips replicas, opens a primary transaction with savepoints, and rolls it back at teardown. See [Testing](testing.md) for full details.
