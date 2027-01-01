# Models and Factories

Karu's models are [SQLAlchemy](https://docs.sqlalchemy.org/en/21/orm/) models. `karu.orm` adds the base class, mixins and column types below.

## Models (`karu.orm`)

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
    posts: Mapped[list["Post"]] = relationship(
        init=False, back_populates="author", passive_deletes="all"
    )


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
    post = Post(title="Hello", author_id=1)
    session.add(post)
    await session.flush()  # populates DB-generated defaults/IDs inside the transaction

async with db.session(read_only=True) as session:
    query = select(Post).options(selectinload(Post.author)).order_by(Post.created_at.desc())
    posts = (await session.scalars(query)).all()
```

> **Transactions and `flush()`:** `db.session()` opens a transaction and automatically commits when the `async with` block exits (or rolls back on error). Do not call `await session.commit()` inside the block; call `await session.flush()` when you need a database-generated ID or constraint check before the block finishes.

- **Keys:** `orm.Uuid7Key` and `orm.UlidKey` add an `id` that is known as soon as the object exists. For a number that the database counts up, use `mapped_column(primary_key=True, init=False)`.
- **Timestamps:** `orm.Timestamps` fills `created_at` and `updated_at`.
- **Relations** load only when you ask for them, with `selectinload()`, `joinedload()` or `await session.refresh(post, ["author"])`. Reading one that needs a query raises an error that says so. On a one-to-many `relationship()` whose foreign key uses a database-level `on_delete` rule (`"restrict"`, `"cascade"`, or `"set null"`), pass `passive_deletes="all"` so `await session.delete(parent)` lets the database enforce the constraint (raising `ForeignKeyViolationError` → `409` on `restrict`) instead of SQLAlchemy trying `UPDATE ... SET fk = NULL` (which fails with a `500` on `NOT NULL` columns).
- **A delete that is refused:** an Inertia delete with `InertiaMiddleware(render_errors=True)` goes back to its page with a general message. To word it yourself, or for a template's form, which gets the `409` page, catch the error around the whole `db.session()` block: `except ForeignKeyViolationError:` (from `karu.db`), then `request.session.flash("error", ...)` and `redirect(...)`.
- **Soft deletes:** with `orm.SoftDeletes`, `await session.delete(post)` sets `deleted_at`, and doesn't cascade to related rows. Queries, relations and `update()` leave deleted rows out. A relation with `cascade="all, delete"` or `delete-orphan` raises an error instead of removing rows of such a model, unless you use `orm.force_delete()`. Deleting a parent for good doesn't see its already deleted children, so give the foreign key `on_delete="cascade"` or `on_delete="set null"` in the migration. Add `.execution_options(with_trashed=True)` to include them, and set `deleted_at = None` to restore one. `await orm.force_delete(session, post)` removes the row. A `delete(Post)` statement raises an error unless it has `.execution_options(force_delete=True)`. In the session that deleted a post, `session.get()` still returns it. `session.merge()` doesn't find deleted rows, also not for the relations that an object has loaded: use `session.add()`. Bulk updates with a list of rows and `insert().from_select()` can't leave deleted rows out, so they raise an error without `with_trashed=True`.
- **Deleted parents:** a relation to a soft-deleted row is `None`, also if its annotation is `Mapped[Author]`. If the parent's model has `orm.SoftDeletes`, write `Mapped[Author | None]`, so that a type checker reminds you. To load deleted parents too, add `.execution_options(with_trashed=True)` to the query. It then also returns the deleted rows of the query itself, unless you add `.where(Post.deleted_at.is_(None))`.
- **Pages:** `await orm.paginate(session, query, page=1, per_page=15)`, `orm.simple_paginate(...)` without a count, and `orm.cursor_paginate(session, query, order_by=Post.created_at, direction="desc", cursor=...)` return the [paginators](#pagination-karupagination) for a `select()`. A cursor page sorts by `order_by`, then by the primary key, and ignores the query's own order. Pass `cursor=request.query_params.get("cursor")`: the request isn't read for you, so without it every call returns the first page. Load lists with `selectinload()`: a page refuses `joinedload()` for them.
- **Routes:** `await orm.from_route(session, Post, request)` finds the post for the `{post}` parameter, or raises a 404. Set `__route_key__: ClassVar[str] = "slug"` to look it up by another column, and pass a `select()` instead of the model to load relations. `await orm.from_key(session, Post, text, by=Post.slug)` does the same for a key that comes from elsewhere, such as `request.query_params.get("slug")`. A model whose primary key has several columns needs `__route_key__` or `by=`. In a query with joins or aliases, `by=` can be a column of any model or alias that the query names.
- **Column types:** `datetime`, `time`, `Decimal`, `UUID` and enum annotations use Karu's types, which store values as the query builder does. An enum is stored as its value, and saving a value that it doesn't have raises an error. `Decimal` works for every `decimal()` column. Give the digits, `mapped_column(orm.Numeric(10, 2))`, to round a longer value as PostgreSQL does; without them SQLite refuses it. A new object keeps the value you gave it, `Decimal("0.1")`, while a later read has the scale of the column, `Decimal("0.10")`. To answer a create with the stored value, call `await session.flush()` and `await session.refresh(order)` first. See [Decimals on SQLite](database-and-migrations.md#decimals-on-sqlite). `int` is 64 bits, as `id()` and `big_integer()` columns are. Use `orm.Json` for `json()` and `jsonb()` columns, and assign a new value to save a change.
- **Secrets:** mark a column that must not leave the server, such as a password hash, with `mapped_column(info=orm.HIDDEN)`. `mapped_column(orm.EncryptedText)` encrypts text with `APP_KEY` before it is stored, and `orm.EncryptedText(SecretStr)` reads it back as a `SecretStr`. Both kinds stay out of JSON, Pydantic dumps, the API document and logs. Code that shows the columns of any model, such as an export, leaves out the names in `orm.hidden_fields(Post)`. An encrypted column can't be searched. This protects the model only: a request or form model that receives the same value declares it as `SecretStr` too, or it shows in that model's dumps.
- **JSON** has the columns and relations that are loaded. A related object leaves out the other side of its relation (`back_populates`), so `author.posts` doesn't repeat the author. Override `__karu_json__` to return something else, or use a Pydantic model for a response with a fixed shape. A relation that isn't loaded is left out of the JSON without an error, so load everything that a page needs. The API document describes the columns, not the relations. Fields that aren't columns or relations are left out.
- **Events:** saving sends `orm.Creating`, `orm.Created` and the other [model events](async-and-operations.md), and calls hook methods such as `before_create()`. They happen when the session sends its changes, inside the transaction. An error in a listener stops the save. Statements that change many rows send no events. The database's own `ON DELETE` rules and a foreign key that is cleared because its parent was deleted send none either. `orm.muted(Post)` turns events and hooks off: put it around the whole `db.session()` block, because that is when changes are sent.
- **Factories:** `Factory.for_model(Post, ...)` takes these models too, as in [Factories](#factories-karufactory). `create()` saves in its own block and returns an object that belongs to no session: use `session.add(post)` before you change it. `create_many()` saves all of its rows or none. A factory can also set fields that `__init__` leaves out, such as `id`.
- **Login:** `Options(users=ModelUsers(User))` takes these models too, as in [Validation and security](validation-and-security.md). It changes a password or remember token with its own statement, which sends no events and leaves `updated_at` alone.
- **Search:** list the class in `Options(searchable_models=...)`, as in [Search](integrations-and-io.md). Saving a model updates its index after the commit.
- **Validation:** [`Unique(Post)` and `Exists(Post)`](validation-and-security.md) look in the model's table.
- **Jobs and queued events** can't hold a model. Pass its `id` and load it in the job.
- Two model objects are equal only if they are the same object. `repr()` shows the loaded columns.

### Relations

Relations are SQLAlchemy's `relationship()`. A list of links through a table of their own uses `secondary=`:

```python
from sqlalchemy import Column, ForeignKey, Table

page_tag = Table(
    "page_tag",
    Base.metadata,
    Column("page_id", ForeignKey("pages.id"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id"), primary_key=True),
)


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Page(Base):
    __tablename__ = "pages"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("pages.id"), default=None)
    children: Mapped[list["Page"]] = relationship(init=False)
    tags: Mapped[list[Tag]] = relationship(secondary=page_tag, init=False)


async with db.session() as session:
    page = await session.get_one(Page, 1, options=[selectinload(Page.tags)])
    page.tags.append(Tag(name="python"))
```

Put `init=False` on relations, so that creating a model doesn't replace what isn't loaded. SQLAlchemy finds a class by its name in quotes once all models are imported, which `app/models/__init__.py` does. There is no relation to several kinds of model at once. Use one nullable foreign key, or one link table, for each kind.

[SQLAlchemy's guide](https://docs.sqlalchemy.org/en/21/orm/) covers the rest: joins, aggregates, inheritance and bulk statements.

### Rows of separate tenants

In an app for several companies or teams, a query that forgets to filter shows one customer the data of another. `orm.TenantOwned` adds the filter for you, and raises an error where it can't. Make one mixin that knows who the current tenant is:

```python
from karu import auth, orm
from sqlalchemy.orm import Mapped, mapped_column


class CompanyOwned(orm.TenantOwned, kw_only=True, eq=False, repr=False):
    __tenant_column__ = "company_id"
    company_id: Mapped[int] = mapped_column(init=False)

    @classmethod
    def current_tenant(cls) -> int:
        user = auth.user(User)
        if user is None:
            raise orm.TenantError("Nobody is signed in, so there is no company.")
        return user.company_id


class Invoice(CompanyOwned, Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    total: Mapped[Decimal]
```

In every `db.session()`:

- **Queries** of `Invoice` find only the invoices of the current company. So do relations, joins, subqueries, `session.get()`, and `update()` and `delete()` statements. Raw SQL in a condition, such as `where(text("a = 1 OR b = 2"))`, is put in parentheses, so an `OR` in it can't undo the filter.
- **New rows** get the current company. A row of another company can't be saved or deleted, also not by a relation's cascade, and a saved row can't move to another company.
- **Without a company** they raise the `TenantError` of `current_tenant()`. This also happens in jobs and commands, so decide there which company they work for.
- **Statements that can't be filtered** raise a `TenantError` that says what to write instead. Karu checks the finished SQL, so this includes what a relation or a `column_property()` adds. You meet it with `insert()`, `Invoice.__table__`, `sqlalchemy.orm.join()`, a `secondary=` table of a tenant, a full join, a `select()` as the value of an attribute, other models in the `where()` of an `update()` or `delete()` unless they are in a subquery, an `update()` with a list of rows, and an `update()` or `delete()` of a child model with a table of its own.
- [`Unique` and `Exists`](validation-and-security.md#validation-karuvalidation) look only at the rows of the company. Check every id that a form sends with `Exists(Invoice, "id")`: a foreign key alone accepts the rows of another company.

To reach the rows of all companies, such as for a report, say so:

```python
with orm.all_tenants():
    async with db.session(read_only=True) as session:
        total = await session.scalar(select(func.sum(Invoice.total)))
```

Jobs, background work and callbacks that the block starts don't inherit this. Search indexes are filled from the rows of all tenants.

**What isn't filtered:** raw SQL, `db.table("invoices")`, names in quotes such as `Exists("invoices", "id")`, search results, files, cache entries and broadcast channels. Put the company's id in their conditions, paths, keys and names yourself. A model without the mixin isn't filtered either, so give it to every table with a tenant's data, also to one that only belongs to an invoice. Objects that you loaded before the tenant changed stay readable. `contract_tenant_owned` from `karu.testing.contracts` checks a mixin in your tests.

## Pagination (`karu.pagination`)

`karu.pagination` exports:

- `Paginator` (offset pagination with total count)
- `SimplePaginator` (offset pagination without `COUNT(*)`)
- `CursorPaginator` and `Cursor` (keyset pagination)
- `ScrollMetadata`, returned by `scroll_metadata()` on all three paginators, for Inertia `scroll()` props
- Query helpers: `paginate_query`, `simple_paginate_query`, `cursor_paginate_query`

Every paginator has `.map(fn)` (e.g. to turn models into API resources, keeping the metadata) and `.to_dict()`, and serializes through `karu.web.json_response(...)` / `karu.jsonlib.dumps(...)` **as its `to_dict()`**. JSON payload shapes (`items` holds the page; there is no `data`/`links`/`meta` envelope — build one from these fields if your clients need it):

```text
Paginator (paginate):          {"items": [...], "total": 42, "per_page": 15, "current_page": 2,
                                "last_page": 3, "from": 16, "to": 30, "next_page": 3,
                                "previous_page": 1, "has_more_pages": true}
SimplePaginator (simple_paginate, no COUNT):
                               {"items": [...], "per_page": 15, "current_page": 2, "from": 16,
                                "to": 30, "next_page": 3, "previous_page": 1, "has_more_pages": true}
CursorPaginator (cursor_paginate):
                               {"items": [...], "per_page": 15, "next_cursor": "eyJ...",
                                "prev_cursor": null, "has_more": true}
```

`from` / `to` are 1-based row positions (`null` on an empty page); `next_page` / `previous_page` are `null` at the ends. Pass `next_cursor` back as `cursor=` to fetch the next keyset page.

```python
from sqlalchemy import select
from karu import db, orm

async with db.session(read_only=True) as session:
    page = await orm.paginate(
        session,
        select(Post).order_by(Post.created_at.desc()),
        page=request.query_int("page", 1),
        per_page=20,
    )
    cursor_page = await orm.cursor_paginate(
        session,
        select(Post),
        order_by=Post.created_at,
        direction="desc",
        cursor=request.query_params.get("cursor"),
        per_page=20,
    )
```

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

Give a row its parent with `for_parent()`, and its children with `has()`:

```python
await PostFactory().create(author_id=user.id)
await PostFactory().for_parent(UserFactory(), relation="author").create()
await UserFactory().has(PostFactory(), 3, relation="author").create()
```

## Seeders (`karu.seed`)

Define seeders with `Seeder`, `FunctionSeeder`, or `seeder(name, fn)` (where `fn` receives `db` positionally: `async def seed_users(db: DB) -> None: ...`, wrapped via `UserSeeder = seeder("users", seed_users)`), register them on `Options(seeders=[...])` (or `registrar.seeders(...)`), and run them via `SeedRunner` or the `db:seed` command:

```python
from karu.db import DB
from karu.seed import seeder


async def seed_users(db: DB) -> None:
    await UserFactory().count(5).create_many(db=db)


UserSeeder = seeder("users", seed_users)
```

- `db:seed [--force] [--seeder=<name> | --class=<name>] [--mute-events]`

## Audit trail (`karu.audit`)

Enable per-`App` field-level audit logging with `Options(audit=True)` (or `Options(audit=AuditConfig(...))`) and add `audit_migration()` to `Options.migrations`:

```python
from karu import AuditConfig, Options, orm
from karu.audit import audit_migration


class Article(orm.Auditable, orm.SoftDeletes, orm.Timestamps, Base):
    __tablename__ = "articles"
    __audit_exclude__ = ("view_count",)
    __audit_redact__ = ("reviewer_note",)
    ...


options = Options(
    audit=AuditConfig(mode="opt_in"),  # or mode="all" with __audit__ = False to opt out
    migrations=(audit_migration(), ...),
)
```

Changes are captured in two phases per session (`before_flush` snapshots diffs while attribute history is intact; `after_flush_postexec` resolves DB-assigned primary keys and writes entries in the same transaction) and record `entity_type`, `entity_id`, `action` (`create`, `update`, `soft_delete`, `restore`, `delete`), field diffs, `user_id`, `request_id`, and `created_at` from `karu.dates.now()`. Columns marked `info=orm.HIDDEN`, `EncryptedText`, `SecretStr`, `__audit_redact__`, `AuditConfig.redact_fields`, and `log_secret_keys` are recorded as `[REDACTED]`.

Query history with `await karu.audit.list(...)` or `await karu.audit.for_entity(Article, article.id)`, prune old entries with `await karu.audit.prune_before(moment)`, temporarily suppress capture in the current async context with `with karu.audit.paused():`, and test with `with client.fake_audit() as fake:` (`AuditFake`) and `contract_audit_store`. When `karu-contrib[admin]` is installed and auditing is enabled, operators can browse and filter entries at `/admin/audit`.

## Testing with `RefreshDatabase`

Wrap database tests in `RefreshDatabase` (from `karu.testing` or `client.refresh_database(seed=False, statement_savepoints=True)`): it runs migrations once, optionally seeds once via `seed_once()`, strips replicas, opens a primary transaction with savepoints, and rolls it back at teardown. See [Testing](testing.md) for full details.

