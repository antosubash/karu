# Upgrading

## Models from 0.1.0

Version 0.2.1 removes the `model` package of 0.1.0. Models are now SQLAlchemy classes, with a small package, `karu.orm`, on top. Your tables, migrations and stored data stay as they are, including encrypted columns. Move every model at once, as the two kinds can't be mixed.

| In 0.1.0 | Now |
| --- | --- |
| `@model.dataclass(table="posts")` | `class Post(Base)` with `__tablename__ = "posts"`, and one `class Base(orm.Model, DeclarativeBase)` per app |
| `id: Annotated[int \| None, model.pk()] = None` | `id: Mapped[int] = mapped_column(primary_key=True, init=False)` |
| `model.uuid7_pk()` | the mixin `orm.Uuid7Key`. The key is a `uuid.UUID`, not text |
| `model.ulid_pk()` | the mixin `orm.UlidKey` |
| `model.created_at_col()`, `model.updated_at_col()` | the mixin `orm.Timestamps` |
| `model.soft_delete_col()` | the mixin `orm.SoftDeletes` |
| `model.json_col()` | `mapped_column(orm.Json)` |
| `model.hidden()` | `mapped_column(info=orm.HIDDEN)` |
| `model.encrypted()` | `mapped_column(orm.EncryptedText)`, or `orm.EncryptedText(SecretStr)` |
| `BelongsTo`, `HasOne`, `HasMany` | `relationship()` |
| `BelongsToMany` | `relationship(secondary=...)` |
| `MorphTo`, `MorphMany`, `MorphToMany` | not available. Use one nullable foreign key, or one link table, per kind of model |
| `await model.create(Post, {...})` | `session.add(Post(...))` |
| `await model.update(post, {...})` | set the attributes inside `db.session()` |
| `await model.find(Post, id)` | `await session.get(Post, id)` |
| `await model.find_or_fail(Post, id)` | `await session.get_one(Post, id)` |
| `await model.delete(post)` | `await session.delete(post)` |
| `await model.delete(post, force=True)` | `await orm.force_delete(session, post)` |
| `await model.restore(post)` | `post.deleted_at = None` |
| `await model.save(post)` | `session.add(post)` |
| `await model.fresh(post)`, `model.refresh(post)` | `await session.refresh(post)` after `session.add(post)` |
| `await model.upsert(...)`, `insert_many(...)` | `session.execute()` with SQLAlchemy's `insert(Post)` for your database. Not `db.table(...)`, which skips encryption and the model's defaults |
| `first_or_create`, `update_or_create` | a `select()`, then `session.add(...)` if nothing was found. See below |
| `model.key(post)` | `post.id` |
| `model.is_same(a, b)` | `type(a) is type(b) and a.id is not None and a.id == b.id` |
| `await model.load(post, "author")` | `await session.refresh(post, ["author"])`, or `selectinload` in the query |
| `attach`, `detach`, `sync`, `toggle` | change the relationship's list |
| `.with_count("comments")`, `.has("comments")` | `select(func.count())`, or `Post.comments.any()` |
| `model.query(Post).where("title", "x").get()` | `(await session.scalars(select(Post).where(Post.title == "x"))).all()` |
| `await query.paginate(page=2)` | `await orm.paginate(session, select(Post), page=2)` |
| `await query.cursor_paginate(order_column="id")` | `await orm.cursor_paginate(session, select(Post), order_by=Post.id)` |
| `await model.from_route(Post, request)` | `await orm.from_route(session, Post, request)` |
| `.with_("author")` | `.options(selectinload(Post.author))` |
| `.with_trashed()` | `.execution_options(with_trashed=True)` |
| `.only_trashed()` | `.execution_options(with_trashed=True)` and `.where(Post.deleted_at.is_not(None))` |
| `model.muted(Post)` | `orm.muted(Post)` |
| the `morphs` option and `morphs()` on the registrar | remove them |
| `contract_model_*` in `karu.testing.contracts` | `contract_orm_models` |

Things that behave differently:

- Reading and writing happens inside `async with db.session() as session:`, which is one transaction. Without the block, nothing is saved.
- An object from an earlier session is saved only after `session.add(post)`.
- Events are sent when the session sends its changes: at the end of the block, before a query, or at `await session.flush()`. The names and hook methods are the same, now imported from `karu.orm`. A queued listener can't take a model event. Listen after the commit and dispatch a job with the `id`.
- Factories and seeders work with the new classes. After `post = await factory.create()`, use `session.add(post)` to change it.
- `to_searchable_array()` can use a relation only if it has `relationship(lazy="selectin")` or is named in `__search_relations__`.
- `url_for` still takes a model in place of its key, and `__route_key__` still works.
- `factory.create()` saves SQLAlchemy models and `Factory.for_table()` rows. It no longer saves other classes.
- `ModelUsers` takes the new classes. Coming from 0.1.0, everyone has to log in once more. After that, users stay logged in if the class keeps its name and module.
- `Unique` and `Exists` take the new classes too. `where={...}` uses the model's field names.
- Encrypted columns stay out of JSON, as hidden ones do.
- A job or queued event can't hold a model. Pass its `id`.
- A Pydantic model with a field such as `post: Post` accepts a `Post` object, but doesn't build one from a dictionary.
- Two objects for the same row are equal only inside one session. Compare their `id` instead.
- Two requests can both find no row and both add one. The old helpers handled that. Now add inside `async with session.begin_nested():` with a unique index on the column, catch `sqlalchemy.exc.IntegrityError`, and `select()` again.
- `is_same` also told databases apart. Compare rows of one database only.
- A bulk `delete(Post)` statement raises for a model with `SoftDeletes`. Delete the objects one by one, or use `update(Post).values(deleted_at=karu.dates.now())`.
- There is no replacement method for `HasOneThrough`, `HasManyThrough` and `HasOneOfMany` relations, or for `replicate`, `chunk`, `sole` and `increment`. Write them as SQLAlchemy queries and `update()` statements.
- Enum fields keep storing the member's value, as before, so `Mapped[Status]` reads old rows. A column declared with `sa.Enum(Status)` stores the name instead.
- `Mapped[int]` is a 64-bit number, which `id()` and `big_integer()` columns need. Declare `mapped_column(sa.Integer)` if you want 32 bits.
