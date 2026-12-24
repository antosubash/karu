"""The base model, its mixins and column types, and rows shared with the older models."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    aliased,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from karu import model, orm
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, open_db
from karu.schema import Blueprint, Schema


class Base(orm.Model, DeclarativeBase):
    pass


class Author(orm.UlidKey, orm.Timestamps, Base):
    __tablename__ = "sa_authors"

    name: Mapped[str]
    posts: Mapped[list[Post]] = relationship(init=False, back_populates="author")


class Post(orm.Uuid7Key, orm.SoftDeletes, orm.Timestamps, Base):
    __tablename__ = "sa_posts"

    title: Mapped[str]
    author_id: Mapped[str | None] = mapped_column(sa.ForeignKey("sa_authors.id"), default=None)
    price: Mapped[Decimal | None] = mapped_column(default=None)
    opens: Mapped[time | None] = mapped_column(default=None)
    day: Mapped[date | None] = mapped_column(default=None)
    active: Mapped[bool] = mapped_column(default=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(orm.Json, default=None)
    author: Mapped[Author | None] = relationship(init=False, back_populates="posts")


@model.dataclass(kw_only=True, table="sa_posts")
class OldPost(model.Model):
    id: Annotated[str | None, model.uuid7_pk()] = None
    title: str
    author_id: str | None = None
    price: Decimal | None = None
    opens: time | None = None
    day: date | None = None
    active: bool = True
    meta: Annotated[dict[str, Any] | None, model.json_col()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None


def _posts(t: Blueprint) -> None:
    t.uuid().primary()
    t.string("title")
    t.ulid("author_id").nullable()
    t.decimal("price", 30, 10).nullable()
    t.time("opens").nullable()
    t.date("day").nullable()
    t.boolean("active")
    t.jsonb("meta").nullable()
    t.soft_deletes_tz()
    t.timestamps_tz()


def _authors(t: Blueprint) -> None:
    t.ulid().primary()
    t.string("name")
    t.timestamps_tz()


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("sa_authors", _authors)
        await Schema(db).create("sa_posts", _posts)
        yield db
    finally:
        await db.close()


VALUES: dict[str, Any] = {
    "title": "x",
    "price": Decimal("1234567890.25"),
    "opens": time(9, 30),
    "day": date(2026, 3, 1),
    "active": False,
    "meta": {"tags": ["a", "é"], "n": 1.5, "none": None},
}


async def _stored(db: DB, key: object) -> dict[str, Any]:
    cast = ", ".join(f"CAST({name} AS TEXT) AS {name}" for name in (*VALUES, "id", "deleted_at"))
    return await db.select_one(
        f"SELECT {cast} FROM sa_posts WHERE CAST(id AS TEXT) = :id",  # noqa: S608
        {"id": str(key)},
    )


async def test_both_kinds_of_model_store_the_same_values(handle: DB) -> None:
    old = await model.create(OldPost, VALUES, db=handle)
    async with handle.session() as s:
        new = Post(**VALUES)
        s.add(new)
    before, after = await _stored(handle, old.id), await _stored(handle, new.id)
    assert json.loads(before.pop("meta")) == json.loads(after.pop("meta")) == VALUES["meta"]
    assert before | {"id": ""} == after | {"id": ""}


async def test_each_kind_of_model_reads_and_finds_rows_of_the_other(handle: DB) -> None:
    old = await model.create(OldPost, VALUES, db=handle)
    async with handle.session() as s:
        s.add(Post(**VALUES))
    async with handle.session(read_only=True) as s:
        found = await s.get_one(Post, UUID(str(old.id)))
        assert {name: getattr(found, name) for name in VALUES} == VALUES
        assert found.created_at == old.created_at
        for name, value in VALUES.items():
            if name != "meta":
                query = sa.select(Post).where(getattr(Post, name) == value)
                assert len((await s.scalars(query)).all()) == 2, name
    for row in await model.query(OldPost, db=handle).get():
        assert {name: getattr(row, name) for name in VALUES} == VALUES
        assert await model.find(OldPost, row.id, db=handle) == row


async def test_many_digits_are_stored_as_the_query_builder_stores_them(handle: DB) -> None:
    price = Decimal("12345678901234567890.0123456789")
    async with handle.session() as s:
        post = Post(title="x", price=price)
        s.add(post)
    other = Post(title="y")
    row = {"id": str(other.id), "title": "y", "active": True, "price": price}
    await handle.table("sa_posts").insert(row)
    async with handle.session(read_only=True) as s:
        prices = (await s.scalars(sa.select(Post.price))).all()
        assert prices[0] == prices[1]
        if handle.dialect.name == "postgresql":  # SQLite keeps about 15 digits
            assert prices[0] == price


async def test_json_none_is_null_and_secrets_are_refused(handle: DB) -> None:
    async with handle.session() as s:
        s.add(Post(title="x", meta=None))
    assert await handle.table("sa_posts").where_null("meta").count() == 1
    with pytest.raises(DBError):
        async with handle.session() as s:
            s.add(Post(title="y", meta={"token": SecretStr("hidden")}))
    assert await handle.table("sa_posts").count() == 1


async def test_keys_are_known_before_saving(handle: DB) -> None:
    post, author = Post(title="x"), Author(name="a")
    assert post.id.version == 7
    assert len(author.id) == 26
    given = UUID("01a2a967-b58c-7e9e-8804-332c63d0c3dc")
    assert Post(title="x", id=given).id == given
    async with handle.session() as s:
        await s.execute(sa.insert(Post), [{"title": "a"}, {"title": "b"}])
        assert len(set(await s.scalars(sa.select(Post.id)))) == 2


async def test_timestamps(handle: DB) -> None:
    async with handle.session() as s:
        post = Post(title="x")
        s.add(post)
    assert post.created_at == post.updated_at
    assert abs(datetime.now(UTC) - post.created_at) < timedelta(minutes=1)
    created = post.created_at
    async with handle.session() as s:
        s.add(post)
        post.title = "y"
    assert post.updated_at > created == post.created_at


async def test_models_are_compared_by_identity_and_shown_without_a_query() -> None:
    post = Post(title="x")
    assert post != Post(title="x", id=post.id)
    assert len({post, post}) == 1
    assert "title='x'" in repr(post)
    assert "author=" not in repr(post)
    with pytest.raises(TypeError):
        Post("x")


async def _author_with_posts(handle: DB) -> tuple[Author, Post, Post]:
    async with handle.session() as s:
        author = Author(name="a")
        kept, gone = (
            Post(title="kept", author_id=author.id),
            Post(title="gone", author_id=author.id),
        )
        s.add_all([author, kept, gone])
    async with handle.session() as s:
        await s.delete(gone)  # loaded by another session
    return author, kept, gone


async def test_soft_deleted_rows_are_hidden_everywhere(handle: DB) -> None:
    _, _, gone = await _author_with_posts(handle)
    assert await handle.table("sa_posts").count() == 2
    assert gone.deleted_at is not None
    async with handle.session(read_only=True) as s:
        assert [p.title for p in await s.scalars(sa.select(Post))] == ["kept"]
        assert await s.scalar(sa.select(sa.func.count()).select_from(Post)) == 1
        assert await s.scalar(sa.select(sa.func.count(Post.id))) == 1
        other = aliased(Post)
        assert len((await s.scalars(sa.select(other))).all()) == 1
        joined = sa.select(Post.title).select_from(Author).join(Author.posts)
        assert (await s.scalars(joined)).all() == ["kept"]
        assert await s.get(Post, gone.id) is None
        any_gone = sa.select(Author).where(Author.posts.any(Post.title == "gone"))
        assert (await s.scalars(any_gone)).all() == []
        nested = sa.select(Author).where(
            Author.id.in_(sa.select(Post.author_id).where(Post.title == "gone"))
        )
        assert (await s.scalars(nested)).all() == []
        both = sa.union_all(sa.select(Post.title), sa.select(Post.title))
        assert (await s.scalars(both)).all() == ["kept", "kept"]
    for load in (selectinload, joinedload):
        async with handle.session(read_only=True) as s:
            found = (await s.scalars(sa.select(Author).options(load(Author.posts)))).unique().one()
            assert [p.title for p in found.posts] == ["kept"]
            await s.refresh(found, ["posts"])
            assert [p.title for p in found.posts] == ["kept"]


async def test_trashed_rows_can_be_read_and_restored(handle: DB) -> None:
    _, _, gone = await _author_with_posts(handle)
    async with handle.session() as s:
        everything = sa.select(Post).execution_options(with_trashed=True)
        assert len((await s.scalars(everything)).all()) == 2
        trashed = (await s.scalars(everything.where(Post.deleted_at.is_not(None)))).one()
        assert await s.get(Post, gone.id, execution_options={"with_trashed": True}) is trashed
        trashed.deleted_at = None
    async with handle.session() as s:
        assert len((await s.scalars(sa.select(Post))).all()) == 2


async def test_updating_many_rows_leaves_trashed_ones_alone(handle: DB) -> None:
    await _author_with_posts(handle)
    async with handle.session() as s:
        await s.execute(sa.update(Post).values(title="new"))
    assert sorted(await handle.table("sa_posts").pluck("title")) == ["gone", "new"]
    async with handle.session() as s:
        restore = sa.update(Post).values(deleted_at=None).execution_options(with_trashed=True)
        await s.execute(restore)
        assert len((await s.scalars(sa.select(Post))).all()) == 2


async def test_deleting_for_good(handle: DB) -> None:
    author, _, gone = await _author_with_posts(handle)
    async with handle.session() as s:
        await orm.force_delete(s, gone)
    assert await handle.table("sa_posts").pluck("title") == ["kept"]
    with pytest.raises(TypeError, match="for good"):
        async with handle.session() as s:
            await s.execute(sa.delete(Post))
    async with handle.session() as s:
        await s.execute(sa.delete(Post).execution_options(force_delete=True))
        await s.delete(await s.get_one(Author, author.id))
    assert await handle.table("sa_posts").count() == 0
    assert await handle.table("sa_authors").count() == 0


async def test_unloaded_relation_says_how_to_load_it(handle: DB) -> None:
    _, kept, _ = await _author_with_posts(handle)
    async with handle.session() as s:
        post = await s.get_one(Post, kept.id)
        with pytest.raises(RuntimeError, match=r"selectinload\(Post\.author\)"):
            _ = post.author
        await s.refresh(post, ["author"])
        assert post.author is not None and post.author.name == "a"
        s.expire(post, ["title"])
        with pytest.raises(RuntimeError, match="column of Post"):
            _ = post.title


async def test_text_and_core_statements_are_left_alone(handle: DB) -> None:
    await _author_with_posts(handle)
    async with handle.session(read_only=True) as s:
        text = sa.text("SELECT * FROM sa_posts")
        assert len((await s.scalars(sa.select(Post).from_statement(text))).all()) == 2
        assert len((await s.execute(sa.select(Post.__table__))).all()) == 2
        assert await s.scalar(sa.select(sa.literal(1))) == 1
