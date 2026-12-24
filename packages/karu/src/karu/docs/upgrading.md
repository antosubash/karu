# Upgrading

## Models from 0.1.0

`karu.model` is being replaced by SQLAlchemy's ORM and a small package, `karu.orm`. Both work today. `karu.model` will be removed before the next release, and this page will be complete by then. Your tables and migrations stay as they are.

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
| `model.query(Post).where("title", "x").get()` | `(await session.scalars(select(Post).where(Post.title == "x"))).all()` |
| `await query.paginate(page=2)` | `await orm.paginate(session, select(Post), page=2)` |
| `await query.cursor_paginate(order_column="id")` | `await orm.cursor_paginate(session, select(Post), order_by=Post.id)` |
| `await model.from_route(Post, request)` | `await orm.from_route(session, Post, request)` |
| `.with_("author")` | `.options(selectinload(Post.author))` |
| `.with_trashed()` | `.execution_options(with_trashed=True)` |

Things that behave differently:

- Reading and writing happens inside `async with db.session() as session:`, which is one transaction. Without the block, nothing is saved.
- An object from an earlier session is saved only after `session.add(post)`.
- Events are sent when the session sends its changes: at the end of the block, before a query, or at `await session.flush()`. The names and hook methods are the same, in `karu.orm` instead of `karu.model`. A queued listener can't take a model event. Listen after the commit and dispatch a job with the `id`.
- Factories and seeders work with the new classes. After `post = await factory.create()`, use `session.add(post)` to change it.
- `to_searchable_array()` can use a relation only if it has `relationship(lazy="selectin")`.
- `ModelUsers` takes the new classes. Users stay logged in if the class keeps its name and module.
- `Unique` and `Exists` take the new classes too. `where={...}` uses the model's field names.
- Encrypted columns stay out of JSON, as hidden ones do.
- A job or queued event can't hold a model. Pass its `id`.
- A Pydantic model with a field such as `post: Post` accepts a `Post` object, but doesn't build one from a dictionary.
- Two objects for the same row are equal only inside one session. Compare their `id` instead.
