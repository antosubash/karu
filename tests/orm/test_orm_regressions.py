"""Regression tests covering all 14 Phase 2b Codex review findings (+ _MORPHS freeze)."""

from __future__ import annotations

import asyncio
import contextvars
import random
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from types import MappingProxyType
from typing import Annotated, Any, cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import pytest

from karu import model
from karu._internal.json import SecretStr, decode_json, encode_json_str
from karu.config.models import DatabaseConfig
from karu.db import DB, QueryEvent, UniqueViolationError, open_db
from karu.factory._faker import make_fake
from karu.pagination import Cursor, cursor_paginate_query
from karu.schema import Schema
from karu.testing.contracts._model_schema import (
    Author,
    Post,
    Profile,
    Role,
    Tag,
    Video,
    create_contract_schema,
)
from karu.testing.contracts.model import _MORPHS
from karu.testing.services import require_postgres


def _with_search_path(pg_url: str, schema_name: str) -> str:
    parsed = urlparse(pg_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing = params.get("options", "").strip()
    opt = f"-csearch_path={schema_name}"
    params["options"] = f"{existing} {opt}".strip() if existing else opt
    return urlunparse(parsed._replace(query=urlencode(params)))


@asynccontextmanager
async def _isolated_pg_schema(pg_url: str) -> AsyncGenerator[str]:
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        await admin.exec(f'CREATE SCHEMA "{schema_name}"')
        yield _with_search_path(pg_url, schema_name)
    finally:
        try:
            await admin.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        finally:
            await admin.close()


# Models for regression tests (module-level for forward-ref resolution).
@model.dataclass(kw_only=True, slots=True, table="reg_accounts")
class RegAccount(model.Model):
    id: Annotated[int | None, model.pk()] = None
    slug: str
    email: str
    note: str = ""
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None


@model.dataclass(kw_only=True, slots=True, table="reg_str_morph_comments")
class RegStrMorphComment(model.Model):
    id: Annotated[int | None, model.pk()] = None
    body: str
    commentable_type: str
    commentable_id: str
    commentable: Annotated[Any, model.MorphTo()] = None


@model.dataclass(kw_only=True, slots=True, table="reg_str_items")
class RegStrItem(model.Model):
    id: str
    title: str


@model.dataclass(kw_only=True, slots=True, table="reg_int_morph_comments")
class RegIntMorphComment(model.Model):
    id: Annotated[int | None, model.pk()] = None
    body: str
    commentable_type: str
    commentable_id: int
    commentable: Annotated[Any, model.MorphTo()] = None


# Plain slotted @model.dataclass WITHOUT inheriting from model.Model (#9).
@model.dataclass(kw_only=True, slots=True, table="reg_plain_posts")
class PlainPost:
    id: Annotated[int | None, model.pk()] = None
    author_id: int
    title: str


@model.dataclass(kw_only=True, slots=True, table="reg_plain_authors")
class PlainAuthor:
    id: Annotated[int | None, model.pk()] = None
    name: str
    posts: Annotated[
        list[PlainPost] | None, model.HasMany(target=PlainPost, foreign_key="author_id")
    ] = None


# Nested required relations model (#5).
@model.dataclass(kw_only=True, slots=True, table="reg_n_authors")
class NAuthor(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    posts: Annotated[Any, model.HasMany()] = None


@model.dataclass(kw_only=True, slots=True, table="reg_n_posts")
class NPost(model.Model):
    id: Annotated[int | None, model.pk()] = None
    n_author_id: int
    title: str
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    comments: Annotated[Any, model.HasMany()] = None


@model.dataclass(kw_only=True, slots=True, table="reg_n_comments")
class NComment(model.Model):
    id: Annotated[int | None, model.pk()] = None
    n_post_id: int
    body: str
    approved: int = 0


def _finalize_nested_specs() -> None:
    import dataclasses

    a_spec = model.model_spec(NAuthor)
    NAuthor.__karu_model_spec__ = dataclasses.replace(  # type: ignore[attr-defined]
        a_spec,
        relation_fields=MappingProxyType(
            {"posts": model.HasMany(target=NPost, foreign_key="n_author_id")}
        ),
    )
    p_spec = model.model_spec(NPost)
    NPost.__karu_model_spec__ = dataclasses.replace(  # type: ignore[attr-defined]
        p_spec,
        relation_fields=MappingProxyType(
            {"comments": model.HasMany(target=NComment, foreign_key="n_post_id")}
        ),
    )


_finalize_nested_specs()


async def _create_reg_accounts(db: DB) -> None:
    s = Schema(db)
    await s.create(
        "reg_accounts",
        lambda t: (
            t.id(),
            t.string("slug", 80).unique(),
            t.string("email", 120).unique(),
            t.string("note", 200).default(""),
            t.timestamp_tz("deleted_at").nullable(),
        ),
    )


async def _sqlite_db() -> DB:
    return open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))


# #1 Nested eager loading preserves constraints.
async def test_nested_eager_loading_preserves_head_constraints() -> None:
    db = await _sqlite_db()
    try:
        await create_contract_schema(db)
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        await model.create(Post, {"author_id": a1.id, "title": "Pub", "status": "published"}, db=db)
        await model.create(Post, {"author_id": a1.id, "title": "Draft", "status": "draft"}, db=db)

        def published_only(q: model.ModelQuery[Post]) -> model.ModelQuery[Post]:
            return q.where("status", "published")

        def title_pub(q: model.ModelQuery[Post]) -> model.ModelQuery[Post]:
            return q.where("title", "Pub")

        # Constraint first, then nested path.
        r1 = await (
            model.query(Author, db=db)
            .with_where("posts", published_only)
            .with_("posts.author")
            .get()
        )
        assert r1[0].posts is not None
        assert [p.title for p in r1[0].posts] == ["Pub"]
        assert r1[0].posts[0].author is not None and r1[0].posts[0].author.name == "Alice"

        # Nested path first, then constraint.
        r2 = await (
            model.query(Author, db=db)
            .with_("posts.author")
            .with_where("posts", published_only)
            .get()
        )
        assert r2[0].posts is not None
        assert [p.title for p in r2[0].posts] == ["Pub"]
        assert r2[0].posts[0].author is not None and r2[0].posts[0].author.name == "Alice"

        # Multiple distinct constraints on same head compose.
        r3 = await (
            model.query(Author, db=db)
            .with_where("posts", published_only)
            .with_where("posts", title_pub)
            .with_("posts.author")
            .get()
        )
        assert r3[0].posts is not None and [p.title for p in r3[0].posts] == ["Pub"]
    finally:
        await db.close()


# #2 update_or_insert must not modify soft-deleted records.
# #3 unrelated unique violations must not be swallowed.
async def test_update_or_insert_soft_delete_and_unrelated_unique_error() -> None:
    db = await _sqlite_db()
    try:
        await _create_reg_accounts(db)
        old = await model.create(
            RegAccount, {"slug": "acme", "email": "old@example.com", "note": "orig"}, db=db
        )
        await model.delete(old, db=db)

        # Lookup matches only the soft-deleted row; INSERT hits unique slug and MUST raise
        # instead of silently updating the soft-deleted row.
        with pytest.raises(UniqueViolationError):
            await model.update_or_insert(
                RegAccount,
                {"slug": "acme"},
                {"email": "new@example.com", "note": "mutated"},
                db=db,
            )
        refetched = await model.query(RegAccount, db=db).with_trashed().find_or_fail(old.id)
        assert refetched.note == "orig"
        assert refetched.email == "old@example.com"

        # Active row with unique email; non-matching lookup slug triggers unrelated conflict.
        await model.create(
            RegAccount, {"slug": "beta", "email": "taken@example.com", "note": "b"}, db=db
        )
        with pytest.raises(UniqueViolationError):
            await model.update_or_insert(
                RegAccount, {"slug": "gamma"}, {"email": "taken@example.com", "note": "g"}, db=db
            )
        with pytest.raises(UniqueViolationError):
            await model.first_or_create(
                RegAccount, {"slug": "gamma"}, {"email": "taken@example.com"}, db=db
            )
        with pytest.raises(UniqueViolationError):
            await model.update_or_create(
                RegAccount, {"slug": "gamma"}, {"email": "taken@example.com"}, db=db
            )
    finally:
        await db.close()


# #4 Pivot attributes cannot overwrite relationship identity keys.
async def test_pivot_cannot_override_relationship_keys() -> None:
    db = await _sqlite_db()
    try:
        await create_contract_schema(db)
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        r1 = await model.create(Role, {"name": "reader"}, db=db)
        post = await model.create(Post, {"author_id": a1.id, "title": "Hello"}, db=db)
        tag = await model.create(Tag, {"name": "py"}, db=db)

        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.attach(a1, r1, pivot={"author_id": 999}, relation="roles", db=db)
        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.attach_missing(a1, {r1.id: {"role_id": 999}}, relation="roles", db=db)
        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.sync(a1, {r1.id: {"author_id": 999}}, relation="roles", db=db)
        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.toggle(a1, {r1.id: {"role_id": 999}}, relation="roles", db=db)

        await model.attach(a1, r1, pivot={"assigned_by": "ok"}, relation="roles", db=db)
        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.update_join_row(a1, r1, {"role_id": 999}, relation="roles", db=db)

        # MorphToMany type_column is also protected.
        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.attach(
                post,
                tag,
                pivot={"taggable_type": "video"},
                relation="tags",
                db=db,
                morphs=_MORPHS,
            )
        with pytest.raises(ValueError, match="Cannot override relationship key column"):
            await model.sync(
                post,
                {tag.id: {"taggable_id": 999}},
                relation="tags",
                db=db,
                morphs=_MORPHS,
            )
    finally:
        await db.close()


# #5 Nested required relationships compile to nested correlated EXISTS in SQL.
async def test_nested_with_required_sql_pagination_and_first() -> None:
    db = await _sqlite_db()
    try:
        s = Schema(db)
        await s.create("reg_n_authors", lambda t: (t.id(), t.string("name", 80)))
        await s.create(
            "reg_n_posts",
            lambda t: (
                t.id(),
                t.integer("n_author_id"),
                t.string("title", 80),
                t.timestamp_tz("deleted_at").nullable(),
            ),
        )
        await s.create(
            "reg_n_comments",
            lambda t: (
                t.id(),
                t.integer("n_post_id"),
                t.string("body", 120),
                t.integer("approved").default(0),
            ),
        )

        a1 = await model.create(NAuthor, {"name": "NoComments"}, db=db)
        a2 = await model.create(NAuthor, {"name": "DeletedPostComment"}, db=db)
        a3 = await model.create(NAuthor, {"name": "ApprovedComment"}, db=db)
        await model.create(NPost, {"n_author_id": a1.id, "title": "Quiet"}, db=db)
        dead_post = await model.create(NPost, {"n_author_id": a2.id, "title": "Dead"}, db=db)
        await model.create(NComment, {"n_post_id": dead_post.id, "body": "x", "approved": 1}, db=db)
        await model.delete(dead_post, db=db)
        live_post = await model.create(NPost, {"n_author_id": a3.id, "title": "Live"}, db=db)
        await model.create(
            NComment, {"n_post_id": live_post.id, "body": "unapproved", "approved": 0}, db=db
        )
        await model.create(
            NComment, {"n_post_id": live_post.id, "body": "yay", "approved": 1}, db=db
        )

        q = model.query(NAuthor, db=db).with_required("posts.comments").order_by("id")
        assert await q.count() == 1
        page = await q.paginate(page=1, per_page=1)
        assert page.total == 1
        assert [a.id for a in page.items] == [a3.id]
        first = await q.first()
        assert first is not None and first.id == a3.id
        got = await q.get()
        assert [a.id for a in got] == [a3.id]

        def approved_only(cq: model.ModelQuery[NComment]) -> model.ModelQuery[NComment]:
            return cq.where("approved", 1)

        qw = (
            model.query(NAuthor, db=db)
            .with_required_where("posts.comments", approved_only)
            .order_by("id")
        )
        page_w = await qw.paginate(page=1, per_page=1)
        assert page_w.total == 1
        assert [a.id for a in page_w.items] == [a3.id]
        assert page_w.items[0].posts is not None
        assert page_w.items[0].posts[0].comments is not None
        assert [c.body for c in page_w.items[0].posts[0].comments] == ["yay"]
    finally:
        await db.close()


# #7 Cursor pagination handles tied ordering values without skipping rows.
async def test_cursor_pagination_with_tied_values() -> None:
    db = await _sqlite_db()
    try:
        await create_contract_schema(db)
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        created_ids: list[int] = []
        for idx in range(6):
            score = 10 if idx < 4 else 20
            p = await model.create(
                Post, {"author_id": a1.id, "title": f"P{idx}", "views": score}, db=db
            )
            assert p.id is not None
            created_ids.append(p.id)

        # ModelQuery.cursor_paginate auto-supplies pk tie_breaker.
        seen: list[int] = []
        cursor: str | None = None
        pages = []
        while True:
            pg = await model.query(Post, db=db).cursor_paginate(
                order_column="views", direction="asc", cursor=cursor, per_page=2
            )
            pages.append(pg)
            seen.extend(p.id for p in pg.items if p.id is not None)
            if not pg.has_more:
                break
            cursor = pg.next_cursor
        assert seen == created_ids
        assert len(pages) == 3

        # Backward traversal from page 3 -> page 2 -> page 1.
        back_2 = await model.query(Post, db=db).cursor_paginate(
            order_column="views", direction="asc", cursor=pages[2].prev_cursor, per_page=2
        )
        assert [p.id for p in back_2.items] == created_ids[2:4]
        back_1 = await model.query(Post, db=db).cursor_paginate(
            order_column="views", direction="asc", cursor=back_2.prev_cursor, per_page=2
        )
        assert [p.id for p in back_1.items] == created_ids[0:2]

        # Descending with ties + raw cursor_paginate_query.
        p_desc = await cursor_paginate_query(
            db.table("c_posts").order_by("views", "asc"),
            order_column="views",
            direction="desc",
            per_page=3,
        )
        assert [r["id"] for r in p_desc.items] == list(reversed(created_ids[3:]))
        p_desc2 = await cursor_paginate_query(
            db.table("c_posts"),
            order_column="views",
            direction="desc",
            cursor=p_desc.next_cursor,
            per_page=3,
        )
        assert [r["id"] for r in p_desc2.items] == list(reversed(created_ids[:3]))

        with pytest.raises(ValueError, match="tie-breaker"):
            await cursor_paginate_query(
                db.table("c_posts"),
                order_column="views",
                cursor=Cursor(values=(10,), points_to_next=True),
                per_page=2,
            )
    finally:
        await db.close()


# #8 Deep load_missing traverses already-loaded intermediates.
async def test_deep_load_missing_traverses_loaded_intermediates() -> None:
    db = await _sqlite_db()
    try:
        await create_contract_schema(db)
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        a2 = await model.create(Author, {"name": "Bob"}, db=db)
        await model.create(Profile, {"author_id": a1.id, "bio": "AliceBio"}, db=db)
        await model.create(Post, {"author_id": a1.id, "title": "Hello"}, db=db)

        loaded_a1 = await model.query(Author, db=db).with_("posts.author").find_or_fail(a1.id)
        assert loaded_a1.posts is not None
        assert loaded_a1.posts[0].author is not None
        assert not loaded_a1.posts[0].author.relation_loaded("profile")

        await model.load_missing(loaded_a1, "posts.author.profile", db=db)
        prof = loaded_a1.posts[0].author.profile
        assert prof is not None and prof.bio == "AliceBio"

        # Already loaded None & empty list MUST stay skipped with zero queries.
        loaded_a2 = await model.query(Author, db=db).with_("profile", "posts").find_or_fail(a2.id)
        queries: list[str] = []
        db.on_query(lambda ev: queries.append(ev.sql))
        await model.load_missing(loaded_a2, "profile", "posts.author.profile", db=db)
        assert queries == []
    finally:
        await db.close()


# #9 Plain slotted @model.dataclass without inheriting from Model tracks relations.
async def test_plain_slotted_model_tracks_relations_and_json() -> None:
    db = await _sqlite_db()
    try:
        s = Schema(db)
        await s.create("reg_plain_authors", lambda t: (t.id(), t.string("name", 80)))
        await s.create(
            "reg_plain_posts",
            lambda t: (t.id(), t.integer("author_id"), t.string("title", 80)),
        )
        assert not issubclass(PlainAuthor, model.Model)
        inst = PlainAuthor(id=None, name="Direct")
        assert not hasattr(inst, "__dict__")
        assert "posts" not in decode_json(encode_json_str(inst))

        author = await model.create(PlainAuthor, {"name": "Ada"}, db=db)
        await model.create(PlainPost, {"author_id": author.id, "title": "First"}, db=db)
        fetched = await model.find_or_fail(PlainAuthor, author.id, db=db)
        assert "posts" not in decode_json(encode_json_str(fetched))

        await model.load(fetched, "posts", db=db)
        assert fetched.posts is not None and [p.title for p in fetched.posts] == ["First"]
        loaded_json = decode_json(encode_json_str(fetched))
        assert "posts" in loaded_json and loaded_json["posts"][0]["title"] == "First"
    finally:
        await db.close()


# #11 strip_replicas keeps engine ownership so close() disposes replica pools.
async def test_strip_replicas_disposes_owned_replicas() -> None:
    primary = AsyncMock()
    replica1 = AsyncMock()
    replica2 = AsyncMock()
    db = DB(
        primary,
        open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:"))).dialect,
        read_engines=(replica1, replica2),
    )
    db.strip_replicas()
    assert db.read_engines == ()
    await db.close()
    primary.dispose.assert_awaited_once()
    replica1.dispose.assert_awaited_once()
    replica2.dispose.assert_awaited_once()


# #13 Unseeded factories get independent Faker RNG instances.
def test_unseeded_make_fake_has_independent_rng_state() -> None:
    f1 = make_fake(None)
    f2 = make_fake(None)
    assert f1 is not f2
    if hasattr(f1, "random"):
        assert f1.random is not f2.random
        assert f1.random is not random._inst  # type: ignore[attr-defined]
        f1.seed_instance(12345)
        v1 = f1.random_int(0, 1_000_000)
        f2_before = f2.random.getstate()
        f1.random_int(0, 1_000_000)
        assert f2.random.getstate() == f2_before
        f3 = make_fake(12345)
        assert f3.random_int(0, 1_000_000) == v1


# #14 Polymorphic key matching coerces morph IDs to target PK type.
async def test_morph_to_coerces_pk_types() -> None:
    db = await _sqlite_db()
    try:
        s = Schema(db)
        await create_contract_schema(db)
        await s.create(
            "reg_str_morph_comments",
            lambda t: (
                t.id(),
                t.string("body", 120),
                t.string("commentable_type", 40),
                t.string("commentable_id", 40),
            ),
        )
        await s.create("reg_str_items", lambda t: (t.string("id", 40), t.string("title", 80)))
        await s.create(
            "reg_int_morph_comments",
            lambda t: (
                t.id(),
                t.string("body", 120),
                t.string("commentable_type", 40),
                t.integer("commentable_id"),
            ),
        )

        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        post = await model.create(Post, {"author_id": a1.id, "title": "Coerced"}, db=db)
        c_str = await model.create(
            RegStrMorphComment,
            {"body": "hi", "commentable_type": "post", "commentable_id": str(post.id)},
            db=db,
        )
        await model.load(c_str, "commentable", db=db, morphs={"post": Post, "video": Video})
        assert isinstance(c_str.commentable, Post) and c_str.commentable.title == "Coerced"

        item = await model.create(RegStrItem, {"id": "42", "title": "StrPK"}, db=db)
        c_int = await model.create(
            RegIntMorphComment,
            {"body": "yo", "commentable_type": "item", "commentable_id": 42},
            db=db,
        )
        await model.load(c_int, "commentable", db=db, morphs={"item": RegStrItem})
        assert isinstance(c_int.commentable, RegStrItem) and c_int.commentable.id == item.id
    finally:
        await db.close()


# Bonus: _MORPHS in testing/contracts/model.py is frozen.
def test_contracts_morphs_is_immutable() -> None:
    assert isinstance(_MORPHS, MappingProxyType)
    with pytest.raises(TypeError):
        cast(Any, _MORPHS)["extra"] = Post


# Live PostgreSQL 17 tests for #6, #10, #12.
async def test_postgres_tx_conflict_lock_paginate_and_bulk_counts() -> None:
    pg_url = require_postgres()
    async with _isolated_pg_schema(pg_url) as scoped_url:
        db = open_db(
            DatabaseConfig(
                url=SecretStr(scoped_url),
                read_urls=(SecretStr(scoped_url),),
                sticky=False,
            )
        )
        try:
            await _create_reg_accounts(db)
            await create_contract_schema(db)

            # #6 Conflict recovery inside an ORDINARY transaction (no RefreshDatabase savepoints).
            async def _insert_rival(slug: str, inserted: asyncio.Event) -> None:
                """Insert ``slug`` and commit only once another connection waits for this row."""
                rival = open_db(DatabaseConfig(url=SecretStr(scoped_url)))
                try:
                    async with rival.transaction():
                        await model.create(
                            RegAccount, {"slug": slug, "email": f"{slug}@example.com"}, db=rival
                        )
                        inserted.set()
                        waiting = (
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                        )
                        async with asyncio.timeout(10):
                            while not await rival.scalar(waiting):
                                await asyncio.sleep(0.01)
                finally:
                    await rival.close()

            async def _race[T](slug: str, call: Callable[[], Awaitable[T]]) -> T:
                """Run ``call`` so that its lookup misses the row and its insert collides."""
                inserted = asyncio.Event()
                # A fresh context: the rival must not join this test's transaction.
                rival = asyncio.create_task(
                    _insert_rival(slug, inserted), context=contextvars.Context()
                )
                async with asyncio.timeout(10):
                    await inserted.wait()
                result = await call()
                await rival
                return result

            async with db.transaction() as tx:
                assert tx.statement_savepoints is False
                await model.create(
                    RegAccount, {"slug": "dup", "email": "dup@example.com", "note": "v0"}, db=db
                )
                # (a) Unrelated unique violation rolls back ONLY the savepoint and re-raises.
                with pytest.raises(UniqueViolationError):
                    await model.update_or_insert(
                        RegAccount, {"slug": "other"}, {"email": "dup@example.com"}, db=db
                    )
                # (b) Lookup-key race recovery in first_or_create/update_or_create/update_or_insert
                # keeps the outer Postgres transaction healthy and returns recovered rows!
                got, created = await _race(
                    "race-1",
                    lambda: model.first_or_create(
                        RegAccount, {"slug": "race-1"}, {"email": "alt@example.com"}, db=db
                    ),
                )
                assert not created and got.email == "race-1@example.com"

                upd, created = await _race(
                    "race-2",
                    lambda: model.update_or_create(
                        RegAccount,
                        {"slug": "race-2"},
                        {"email": "alt2@example.com", "note": "v1"},
                        db=db,
                    ),
                )
                assert not created and upd.note == "v1"

                inserted_flag = await _race(
                    "race-3",
                    lambda: model.update_or_insert(
                        RegAccount,
                        {"slug": "race-3"},
                        {"email": "alt3@example.com", "note": "v2"},
                        db=db,
                    ),
                )
                assert inserted_flag is False

                new_row = await model.create(
                    RegAccount, {"slug": "ok", "email": "ok@example.com"}, db=db
                )
                assert new_row.id is not None

            # Verify both rows committed cleanly with recovered update note="v2".
            assert await model.query(RegAccount, db=db).count() == 5
            final = await model.query(RegAccount, db=db).where("slug", "race-3").first_or_fail()
            assert (final.email, final.note) == ("alt3@example.com", "v2")

            # #10 lock_for_update().paginate() on Postgres 17 (must NOT emit COUNT(*) FOR UPDATE)
            # and must route the aggregate read to primary writer.
            await model.create(Author, {"name": "A1"}, db=db)
            await model.create(Author, {"name": "A2"}, db=db)
            events: list[QueryEvent] = []
            db.on_query(events.append)
            async with db.transaction():
                pg = await (
                    model.query(Author, db=db)
                    .lock_for_update()
                    .order_by("id")
                    .paginate(page=1, per_page=1)
                )
                assert pg.total == 2 and len(pg.items) == 1
            assert events and all(not e.is_replica for e in events)
            # Also verify standalone Query.lock_for_update().count() forces writer.
            events.clear()
            assert await db.table("c_authors").lock_for_update().count() == 2
            assert events and all(not e.is_replica for e in events)

            # #12 insert_many and upsert return exact positive row counts on Postgres 17.
            inserted = await model.insert_many(
                RegAccount,
                [
                    {"slug": "b1", "email": "b1@example.com", "note": "n1"},
                    {"slug": "b2", "email": "b2@example.com", "note": "n2"},
                ],
                db=db,
            )
            assert inserted == 2

            upserted = await model.upsert(
                RegAccount,
                [
                    {"slug": "b1", "email": "b1@example.com", "note": "n1-upd"},
                    {"slug": "b3", "email": "b3@example.com", "note": "n3"},
                ],
                conflict_cols=("slug",),
                update_cols=("note",),
                db=db,
            )
            assert upserted == 2

            # ON CONFLICT DO NOTHING returns exact inserted-only count.
            noop = await model.upsert(
                RegAccount,
                [
                    {"slug": "b1", "email": "b1@example.com", "note": "ignored"},
                    {"slug": "b4", "email": "b4@example.com", "note": "n4"},
                ],
                conflict_cols=("slug",),
                update_cols=(),
                db=db,
            )
            assert noop == 1
        finally:
            await db.close()
