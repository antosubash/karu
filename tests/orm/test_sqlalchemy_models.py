"""The base model, its mixins and column types, and rows shared with the older models."""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    aliased,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from karu import orm
from karu._internal.json import SecretStr
from karu._internal.protocols import RouteKeyable
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, open_db
from karu.schema import Blueprint, Schema
from karu.validation import Exists, Unique, ValidationError, field, validate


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


CREATED = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)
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


async def _insert(db: DB, values: dict[str, Any]) -> str:
    """Write a row with the query builder, as an app without models would."""
    key = str(uuid4())
    row = values | {"id": key, "meta": json.dumps(values["meta"])}
    await db.table("sa_posts").insert(row | {"created_at": CREATED, "updated_at": CREATED})
    return key


async def test_a_model_and_the_query_builder_store_the_same_values(handle: DB) -> None:
    written = await _insert(handle, VALUES)
    async with handle.session() as s:
        new = Post(**VALUES)
        s.add(new)
    before, after = await _stored(handle, written), await _stored(handle, new.id)
    assert json.loads(before.pop("meta")) == json.loads(after.pop("meta")) == VALUES["meta"]
    assert before | {"id": ""} == after | {"id": ""}


async def test_a_model_reads_and_finds_rows_of_the_query_builder(handle: DB) -> None:
    written = await _insert(handle, VALUES)
    async with handle.session() as s:
        s.add(Post(**VALUES))
    async with handle.session(read_only=True) as s:
        found = await s.get_one(Post, UUID(written))
        assert {name: getattr(found, name) for name in VALUES} == VALUES
        assert found.created_at == CREATED
        for name, value in VALUES.items():
            if name != "meta":
                query = sa.select(Post).where(getattr(Post, name) == value)
                assert len((await s.scalars(query)).all()) == 2, name


async def test_many_digits_are_exact_or_refused(handle: DB) -> None:
    price = Decimal("12345678901234567890.0123456789")
    sqlite_refuses = (
        pytest.raises(DBError, match="SQLite keeps 15 digits")
        if handle.dialect.name == "sqlite"
        else contextlib.nullcontext()
    )
    with sqlite_refuses:
        async with handle.session() as s:
            s.add(Post(title="x", price=price))
    other = Post(title="y")
    row = {"id": str(other.id), "title": "y", "active": True, "price": price}
    with sqlite_refuses:
        await handle.table("sa_posts").insert(row)
    async with handle.session(read_only=True) as s:
        prices = (await s.scalars(sa.select(Post.price))).all()
        assert prices == ([] if handle.dialect.name == "sqlite" else [price, price])


async def test_large_whole_numbers_are_exact(handle: DB) -> None:
    price = Decimal(2**53 + 1)
    async with handle.session() as s:
        s.add(Post(title="x", price=price))
        assert await s.scalar(sa.select(Post.price).where(Post.price == price)) == price


async def test_a_huge_exponent_is_handled_at_once() -> None:
    huge, dialect = Decimal("1E+999999999"), sqlite.dialect()
    for kind in (orm.Numeric(), orm.Numeric(10, 2)):
        with pytest.raises(ValueError, match=r"would change|too large"):
            kind.process_bind_param(huge, dialect)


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
        Post("x")  # ty: ignore[missing-argument, too-many-positional-arguments]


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


async def test_a_deleted_object_can_be_refreshed(handle: DB) -> None:
    _, _, gone = await _author_with_posts(handle)
    async with handle.session() as s:
        s.add(gone)
        await s.refresh(gone)
        post = (await s.scalars(sa.select(Post))).one()
        await s.delete(post)
        await s.flush()
        await s.refresh(post)
        assert post.deleted_at is not None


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
            await s.execute(sa.delete(Post).execution_options(with_trashed=True))
    async with handle.session() as s:
        await s.delete((await s.scalars(sa.select(Post))).one())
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


def test_the_package_can_be_the_first_import() -> None:
    subprocess.run([sys.executable, "-c", "from karu import orm"], check=True)


async def test_a_cascade_removes_rows_only_when_forced(handle: DB) -> None:
    author, _, _ = await _author_with_posts(handle)
    cascade = Author.posts.property.cascade
    Author.posts.property.cascade = "all, delete-orphan"
    try:
        with pytest.raises(TypeError, match="would delete a Post for good"):
            async with handle.session() as s:
                await s.delete(await s.get_one(Author, author.id))
        with pytest.raises(TypeError, match="would delete a Post for good"):
            async with handle.session() as s:
                loaded = await s.get_one(Author, author.id, options=[selectinload(Author.posts)])
                loaded.posts.clear()
        assert await handle.table("sa_posts").count() == 2
        async with handle.session() as s:
            loaded = await s.get_one(Author, author.id, options=[selectinload(Author.posts)])
            post = loaded.posts.pop()
            await orm.force_delete(s, post)
        assert await handle.table("sa_posts").pluck("title") == ["gone"]
        async with handle.session() as s:
            s.add(Post(title="another", author_id=author.id))
        async with handle.session() as s:
            await orm.force_delete(s, await s.get_one(Author, author.id))
        # The deleted one is left to the foreign key's ON DELETE. This table has no foreign key.
        assert await handle.table("sa_posts").pluck("title") == ["gone"]
    finally:
        Author.posts.property.cascade = cascade


async def test_only_the_forced_delete_may_remove_rows(handle: DB) -> None:
    _, kept, _ = await _author_with_posts(handle)
    with pytest.raises(TypeError, match="would delete a Post for good"):
        async with handle.session() as s:
            post = await s.get_one(Post, kept.id)
            savepoint = await s.begin_nested()
            await orm.force_delete(s, post)
            await savepoint.rollback()
            await s.run_sync(lambda sync: Session.delete(sync, post))  # as a cascade does
    assert await handle.table("sa_posts").count() == 2


async def test_statements_that_read_or_change_deleted_rows(handle: DB) -> None:
    _, kept, gone = await _author_with_posts(handle)
    rows = [{"id": kept.id, "title": "a"}, {"id": gone.id, "title": "b"}]
    async with handle.session() as s:
        with pytest.raises(TypeError, match="also changes deleted ones"):
            await s.execute(sa.update(Post), rows)
        await s.execute(sa.update(Post).execution_options(with_trashed=True), rows)
        both = sa.select(Post.title).union_all(sa.select(Post.title))
        assert (await s.scalars(both)).all() == ["a", "a"]
        copy = sa.insert(Author).from_select(["name"], sa.select(Post.title))
        with pytest.raises(TypeError, match="also reads deleted rows"):
            await s.execute(copy)
        s.add_all([Author(name="a"), Author(name="b")])
    async with handle.session() as s:
        await s.execute(sa.delete(Author).where(Author.name.in_(sa.select(Post.title))))
    assert await handle.table("sa_authors").order_by("name").pluck("name") == ["b"]


async def test_an_object_of_another_open_session_is_not_deleted_silently(handle: DB) -> None:
    async with handle.session() as s:
        s.add(Post(title="x"))
    async with handle.session() as first:
        post = (await first.scalars(sa.select(Post))).one()
        async with handle.session() as second:
            with pytest.raises(InvalidRequestError, match="already attached"):
                await second.delete(post)


async def test_decimals_compare_with_computed_values(handle: DB) -> None:
    async with handle.session() as s:
        s.add_all([Post(title="x", price=Decimal(50)), Post(title="y", price=Decimal(7))])
    async with handle.session() as s:
        total = sa.func.sum(Post.price)
        assert (await s.scalars(sa.select(total).having(total > Decimal(10)))).all() == [57]
        doubled = sa.select(Post.title).where(Post.price * 2 > Decimal("14.5"))
        assert (await s.scalars(doubled)).all() == ["x"]


class RouteBase(orm.Model, DeclarativeBase):
    pass


class RoutePost(orm.Uuid7Key, RouteBase):
    __tablename__ = "route_posts"


class RoutePage(RouteBase):
    __tablename__ = "route_pages"
    __route_key__ = "slug"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    slug: Mapped[str]


def test_a_model_stands_for_its_key_in_a_url() -> None:
    post = RoutePost()
    page = RoutePage(slug="about")

    assert (post.route_key_name(), post.route_key()) == ("id", str(post.id))
    assert (page.route_key_name(), page.route_key()) == ("slug", "about")
    assert isinstance(page, RouteKeyable)


class StoredState(StrEnum):
    DRAFT = "draft"
    LIVE = "live"


class StoredRank(IntEnum):
    LOW = 1
    HIGH = 2


class KindBase(orm.Model, DeclarativeBase):
    pass


class Sized(KindBase):
    __tablename__ = "sa_sized"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    size: Mapped[int]
    state: Mapped[StoredState] = mapped_column(default=StoredState.DRAFT)
    rank: Mapped[StoredRank | None] = mapped_column(default=None)


async def test_enums_and_large_numbers_are_stored_as_before(db_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    big = 6_000_000_000
    try:
        await Schema(db).create(
            "sa_sized",
            lambda t: (
                t.id(),
                t.big_integer("size"),
                t.string("state", 10),
                t.integer("rank").nullable(),
            ),
        )
        # The form that 0.1.0 and the query builder store.
        await db.table("sa_sized").insert(
            {"id": big, "size": big, "state": "live", "rank": StoredRank.HIGH.value}
        )
        async with db.session() as s:
            old = await s.get_one(Sized, big)
            assert (old.size, old.state, old.rank) == (big, StoredState.LIVE, StoredRank.HIGH)
            old.size += 1
            s.add(Sized(size=big, state=StoredState.DRAFT, rank=StoredRank.LOW))
        async with db.session(read_only=True) as s:
            assert await s.scalar(sa.select(Sized.size).where(Sized.id == big)) == big + 1
            drafts = sa.select(Sized.size).where(Sized.state == StoredState.DRAFT)
            assert await s.scalar(drafts) == big
            page = await orm.cursor_paginate(s, sa.select(Sized), order_by=Sized.state, per_page=1)
            rest = await orm.cursor_paginate(
                s, sa.select(Sized), order_by=Sized.state, per_page=1, cursor=page.next_cursor
            )
            assert [r.state for r in (*page.items, *rest.items)] == ["draft", "live"]
        stored = await db.table("sa_sized").where("size", big).first()
        assert stored is not None
        assert (stored["state"], stored["rank"]) == ("draft", 1)
    finally:
        await db.close()


class _Choice(BaseModel):
    value: str


async def _refused(db: DB, value: str, rule: Any) -> bool:
    try:
        await validate(_Choice, {"value": value}, field("value", rule), db=db)
    except ValidationError:
        return True
    return False


async def test_enum_columns_compare_like_the_columns_they_are(db_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create(
            "sa_sized",
            lambda t: (t.id(), t.big_integer("size"), t.string("state", 10), t.integer("rank")),
        )
        async with db.session() as s:
            s.add(Sized(size=1, state=StoredState.LIVE, rank=StoredRank.LOW))
        state: Any = Sized.state
        rank: Any = Sized.rank
        async with db.session(read_only=True) as s:
            for found, expected in (
                (state == "live", 1),
                (state == "bogus", 0),
                (state != "bogus", 1),
                (state.in_(["bogus"]), 0),
                (state.in_(["live", "bogus"]), 1),
                (state.like("li%"), 1),
                (state.startswith("li"), 1),
                (state.contains("iv"), 1),
                (rank > 0, 1),
                (rank == 1, 1),
            ):
                assert len((await s.scalars(sa.select(Sized).where(found))).all()) == expected
        assert await _refused(db, "1", Unique(Sized, "rank"))
        assert not await _refused(db, "1", Exists(Sized, "rank"))
        assert not await _refused(db, "live", Exists(Sized, "state", where={"rank": "1"}))
    finally:
        await db.close()
