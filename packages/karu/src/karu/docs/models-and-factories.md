# Models and Factories

This guide covers the older `karu.model` classes, and [their replacement](#models-with-sqlalchemy-karuorm) at the end. [Upgrading](upgrading.md) lists what replaces what.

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
- Typed keys: `model.key(user) -> int` returns a **saved** model's primary key (raising `ValueError` while it is still `None`), so `id: Annotated[int | None, model.pk()] = None` does not leak `int | None` into call sites (`BookingForm(practitioner_id=model.key(doc))`). Pass the type for string keys: `model.key(doc, str)` (a mismatch raises `TypeError`).

### Hidden columns

`model.hidden()` keeps a column, such as a password hash, out of JSON and Pydantic dumps: responses, broadcasts and `model_dump()`, also when the model is a field of a Pydantic model. A subclass keeps hiding what its parent hides. JSON that Karu stores to read back later, such as cached values and workflow signals, lacks these columns too, and queues refuse such a model. There, pass its id and load it again, because saving a rebuilt copy would erase the column.

### Encrypted columns

`model.encrypted()` stores a **string** encrypted at rest (AES-256-GCM with the app's `APP_KEY`, `"crypt"` domain). The field annotation decides the type you read back:

| Annotation | Write accepts | Read returns |
| --- | --- | --- |
| `Annotated[str \| None, model.encrypted()]` | `str`, `SecretStr`, `Encrypted[str]` | plain `str` |
| `Annotated[SecretStr \| None, model.encrypted()]` (Karu or Pydantic `SecretStr`) | same | `SecretStr` (redacted repr, refuses JSON) |
| `Annotated[Encrypted[str] \| None, model.encrypted()]` | same | `Encrypted[str]` (`.value`, refuses JSON) |

`SecretStr` / `Encrypted` values are unwrapped before encryption (never stored as their `"**********"` mask). Any other value type (`int`, `dict`, `bytes`, ...) raises `TypeError` instead of being silently `str()`-ed — serialize it yourself first (e.g. `karu.jsonlib.dumps(...)`). Ciphertext is bound to the `"crypt"` domain and key, not to a table, column or row so renaming columns never breaks decryption; do not treat a ciphertext copied between rows as tamper-evident.

## CRUD and `ModelQuery`

Top-level CRUD helpers in `karu.model` (pass `db=db` as a keyword argument):

- Read: `query(Post, db=db)`, `find`, `find_or_fail`, `fresh`, `refresh`, `record_exists`, `unique_exists`, `aggregate`, `from_route`, `is_same`.
- Write: `create(Post, {"title": "..."}, db=db)` (dict payload; fields you omit take their dataclass `default` / `default_factory`, exactly like constructing the instance — primary keys and managed timestamps are filled by Karu), `save(post_instance, db=db)` (dataclass instance), `update`, `upsert`, `insert_many`, `first_or_create`, `update_or_create`, `update_or_insert`, `replicate`, `dehydrate_insert`, `dehydrate_update`, `hydrate_row`.
- Soft deletes & removal: `delete(instance, force=False, db=db)`, `restore` (soft-deleted models are excluded automatically unless `.with_trashed()` or `.only_trashed()` is called on `ModelQuery`; pass `force=True` to `delete()` to permanently remove a soft-delete record).

`ModelQuery` methods include:

- Filters & scopes: `where`, `or_where`, `where_eq_if`, `where_contains`, `where_contains_if`, `where_in`, `where_not_in`, `where_null`, `where_not_null`, `where_between`, `where_date`, `where_json`, `when`, `scope`, `with_trashed`, `only_trashed`.
- Ordering & locking: `order_by`, `latest`, `oldest`, `limit`, `without_limit`, `offset`, `lock_for_update`, `use_writer`.
- Execution: `get`, `first`, `first_or_fail`, `sole`, `find`, `find_or_fail`, `count`, `exists`, `pluck`, `value`, `sum`, `avg`, `min`, `max`, `chunk`, `cursor` (an async context manager: `async with model.query(Post).cursor() as posts: async for post in posts: ...`).
- Bulk writes (one SQL statement over the matched rows; return the affected-row count; **no model events or hooks fire**): `update({"status": "archived"})` (field or column names; encrypted / JSON fields are encoded, `updated_at` is touched, unknown keys and the primary key raise `ValueError`), `delete()` (soft delete when the model has `soft_delete_col()`, otherwise a real `DELETE`), `force_delete()` (always `DELETE`; chain `.with_trashed()` to include trashed rows), `restore()` (trashed rows only), `increment(field, amount=1, extra=None)` / `decrement(...)` (`amount` may be a `Decimal`).
- Subqueries: `where_in` / `where_not_in` also accept a `Query` selecting one column or another `ModelQuery` (its primary key is selected unless you chose columns): `model.query(Order).where_in("user_id", model.query(User).where("banned", True))`.
- Relations (all return the same typed `ModelQuery[M]`): `with_(*rels)`, `with_where`, `with_required`, `has`, `has_where`, `doesnt_have`, `has_count_where(rel, op, n)`, `where_belongs_to`, and aggregates `with_count(rel, as_=None)`, `with_sum/avg/min/max(rel, col)`, `with_exists`. Aggregate values are read per row with `model.aggregate(row, "comments_count")` (default alias `<rel>_count`, or the `as_=` name); they are not attributes on the model.
- Pagination: `paginate(page=1, per_page=15)`, `simple_paginate(page=1, per_page=15)`, `cursor_paginate(order_column=None, direction="asc", cursor=None, per_page=15)`. A page number past the end gives an empty page. Rows with no value in `order_column` are included, where the database sorts them. A damaged cursor raises `InvalidCursorError` (`400`).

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
- `ScrollMetadata`, returned by `scroll_metadata()` on all three paginators, for Inertia `scroll()` props
- Query helpers: `paginate_query`, `simple_paginate_query`, `cursor_paginate_query`

Every paginator has `.map(fn)` (e.g. to turn models into API resources, keeping the metadata) and `.to_dict()`, and serializes through `karu.web.json_response(...)` / `karu.jsonlib.dumps(...)` **as its `to_dict()`**. JSON payload shapes (`items` holds the page; there is no `data`/`links`/`meta` envelope — build one from these fields if your clients need it):

```text
Paginator (.paginate):         {"items": [...], "total": 42, "per_page": 15, "current_page": 2,
                                "last_page": 3, "from": 16, "to": 30, "next_page": 3,
                                "previous_page": 1, "has_more_pages": true}
SimplePaginator (.simple_paginate, no COUNT):
                               {"items": [...], "per_page": 15, "current_page": 2, "from": 16,
                                "to": 30, "next_page": 3, "previous_page": 1, "has_more_pages": true}
CursorPaginator (.cursor_paginate):
                               {"items": [...], "per_page": 15, "next_cursor": "eyJ...",
                                "prev_cursor": null, "has_more": true}
```

`from` / `to` are 1-based row positions (`null` on an empty page); `next_page` / `previous_page` are `null` at the ends. Pass `next_cursor` back as `cursor=` to fetch the next keyset page.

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

## Models with SQLAlchemy (`karu.orm`)

New models are SQLAlchemy models. They will replace `karu.model`, which the rest of this guide describes, before the next release.

The app has one base class. Each model picks the mixins that its table needs:

```python
from sqlalchemy import ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from karu import orm


class Base(orm.Model, DeclarativeBase):
    """The base class of every model in this app."""


class Author(orm.Timestamps, Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    posts: Mapped[list["Post"]] = relationship(init=False, back_populates="author")


class Post(orm.Uuid7Key, orm.SoftDeletes, orm.Timestamps, Base):
    __tablename__ = "posts"

    title: Mapped[str]
    body: Mapped[str | None] = mapped_column(default=None)
    tags: Mapped[list[str] | None] = mapped_column(orm.Json, default=None)
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id"))
    author: Mapped[Author] = relationship(init=False, back_populates="posts")
```

Models are dataclasses that take keyword arguments. Migrations stay as they are, with `karu.schema`. Read and write inside [`db.session()`](database-and-migrations.md):

```python
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from karu import db

async with db.session() as session:
    session.add(Post(title="Hello", author_id=1))

async with db.session(read_only=True) as session:
    query = select(Post).options(selectinload(Post.author)).order_by(Post.created_at.desc())
    posts = (await session.scalars(query)).all()
```

- **Keys:** `orm.Uuid7Key` and `orm.UlidKey` add an `id` that is known as soon as the object exists. For a number that the database counts up, use `mapped_column(primary_key=True, init=False)`.
- **Timestamps:** `orm.Timestamps` fills `created_at` and `updated_at`.
- **Relations** load only when you ask for them, with `selectinload()`, `joinedload()` or `await session.refresh(post, ["author"])`. Reading one that needs a query raises an error that says so.
- **Soft deletes:** with `orm.SoftDeletes`, `await session.delete(post)` sets `deleted_at`, and doesn't cascade to related rows. Queries, relations and `update()` leave deleted rows out. A relation with `cascade="all, delete"` or `delete-orphan` raises an error instead of removing rows of such a model, unless you use `orm.force_delete()`. Deleting a parent for good doesn't see its already deleted children, so give the foreign key `on_delete="cascade"` or `on_delete="set null"` in the migration. Add `.execution_options(with_trashed=True)` to include them, and set `deleted_at = None` to restore one. `await orm.force_delete(session, post)` removes the row. A `delete(Post)` statement raises an error unless it has `.execution_options(force_delete=True)`. In the session that deleted a post, `session.get()` still returns it. `session.merge()` doesn't find deleted rows, also not for the relations that an object has loaded: use `session.add()`. Bulk updates with a list of rows and `insert().from_select()` can't leave deleted rows out, so they raise an error without `with_trashed=True`.
- **Pages:** `await orm.paginate(session, query, page=1, per_page=15)`, `orm.simple_paginate(...)` without a count, and `orm.cursor_paginate(session, query, order_by=Post.created_at, direction="desc", cursor=...)` return the [paginators](#pagination-karupagination) for a `select()`. A cursor page sorts by `order_by`, then by the primary key, and ignores the query's own order. Load lists with `selectinload()`: a page refuses `joinedload()` for them.
- **Routes:** `await orm.from_route(session, Post, request)` finds the post for the `{post}` parameter, or raises a 404. Set `__route_key__: ClassVar[str] = "slug"` to look it up by another column, and pass a `select()` instead of the model to load relations.
- **Column types:** `datetime`, `time`, `Decimal` and `UUID` annotations use Karu's types, which store values as the query builder does. Use `orm.Json` for `json()` and `jsonb()` columns, and assign a new value to save a change.
- **Secrets:** mark a column that must not leave the server, such as a password hash, with `mapped_column(info=orm.HIDDEN)`. `mapped_column(orm.EncryptedText)` encrypts text with `APP_KEY` before it is stored, and `orm.EncryptedText(SecretStr)` reads it back as a `SecretStr`. Both kinds stay out of JSON, Pydantic dumps, the API document and logs. An encrypted column can't be searched.
- **JSON** has the columns and relations that are loaded. A related object leaves out the other side of its relation (`back_populates`), so `author.posts` doesn't repeat the author. Override `__karu_json__` to return something else, or use a Pydantic model for a response with a fixed shape. The API document describes the columns, not the relations. Fields that aren't columns or relations are left out.
- **Events:** saving sends `orm.Creating`, `orm.Created` and the other [model events](async-and-operations.md), and calls hook methods such as `before_create()`. They happen when the session sends its changes, inside the transaction. An error in a listener stops the save. Statements that change many rows send no events. The database's own `ON DELETE` rules and a foreign key that is cleared because its parent was deleted send none either. `orm.muted(Post)` turns events and hooks off: put it around the whole `db.session()` block, because that is when changes are sent.
- **Factories:** `Factory.for_model(Post, ...)` takes these models too, as in [Factories](#factories-karufactory). `create()` saves in its own block and returns an object that belongs to no session: use `session.add(post)` before you change it. `create_many()` saves all of its rows or none. A factory can also set fields that `__init__` leaves out, such as `id`.
- **Login:** `Options(users=ModelUsers(User))` takes these models too, as in [Validation and security](validation-and-security.md). It changes a password or remember token with its own statement, which sends no events and leaves `updated_at` alone.
- **Search:** list the class in `Options(searchable_models=...)`, as in [Search](integrations-and-io.md). Saving a model updates its index after the commit.
- **Validation:** [`Unique(Post)` and `Exists(Post)`](validation-and-security.md) look in the model's table.
- **Jobs and queued events** can't hold a model. Pass its `id` and load it in the job.
- Two model objects are equal only if they are the same object. `repr()` shows the loaded columns.
