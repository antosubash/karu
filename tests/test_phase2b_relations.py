"""Focused unit and SQLite tests for karu.model relationships, eager loads, and aggregates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

import pytest

from karu import App, Options, Routes, model
from karu._internal.json import SecretStr, decode_json, encode_json_str
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import DB, QueryEvent, open_db
from karu.routing import Router
from karu.testing import TestClient
from karu.testing.contracts._model_schema import (
    Author,
    Comment,
    Deploy,
    Env,
    Post,
    Profile,
    Project,
    Role,
    Tag,
    Video,
    create_contract_schema,
)
from karu.web import Request, Response
from karu.web import json as json_response


@dataclass(frozen=True, slots=True)
class RolePivot:
    author_id: int
    role_id: int
    assigned_by: str | None = None


@model.dataclass(kw_only=True, slots=True, table="c_authors")
class AuthorWithPivotModel(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    posts_count: int = 0
    roles: Annotated[
        list[Role] | None,
        model.BelongsToMany(
            target=Role,
            table="c_author_role",
            foreign_pivot_key="author_id",
            related_pivot_key="role_id",
            pivot_model=RolePivot,
        ),
    ] = None
    posts: Annotated[list[Post] | None, model.HasMany(target=Post, foreign_key="author_id")] = None


async def _make_db() -> tuple[DB, list[QueryEvent]]:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await create_contract_schema(db)
    events: list[QueryEvent] = []
    db.on_query(events.append)
    return db, events


async def test_eager_load_zero_n_plus_one_and_nested_dotted() -> None:
    db, events = await _make_db()
    try:
        for i in range(5):
            a = await model.create(Author, {"name": f"A{i}"}, db=db)
            await model.create(Profile, {"author_id": a.id, "bio": f"Bio{i}"}, db=db)
            p = await model.create(Post, {"author_id": a.id, "title": f"P{i}"}, db=db)
            await model.create_related(
                p, Comment, {"body": f"C{i}"}, relation="comments", db=db, morphs={"post": Post}
            )

        events.clear()
        authors = await (
            model.query(Author, db=db)
            .with_("profile", "posts.comments", "posts.author")
            .order_by("id")
            .get()
        )
        assert len(authors) == 5
        # Expect: authors, profiles, posts, posts.comments, posts.author => 5 queries (zero N+1).
        assert len(events) == 5
        for a in authors:
            assert a.profile is not None
            assert a.posts is not None and len(a.posts) == 1
            assert a.posts[0].author is not None and a.posts[0].author.id == a.id
    finally:
        await db.close()


async def test_aggregates_zero_n_plus_one_and_dataclass_field() -> None:
    db, events = await _make_db()
    try:
        for i in range(4):
            a = await model.create(Author, {"name": f"A{i}"}, db=db)
            for j in range(i):
                await model.create(
                    Post, {"author_id": a.id, "title": f"P{i}-{j}", "views": 10 * (j + 1)}, db=db
                )

        events.clear()
        rows = await (
            model.query(AuthorWithPivotModel, db=db)
            .with_count("posts")
            .with_sum("posts", "views")
            .with_exists("posts")
            .order_by("id")
            .get()
        )
        # 1 parent query + 3 batched GROUP BY aggregate queries = 4 total.
        assert len(events) == 4
        assert [r.posts_count for r in rows] == [0, 1, 2, 3]
        assert [model.aggregate(r, "posts_views_sum") for r in rows] == [None, 10, 30, 60]
        assert [model.aggregate(r, "posts_exists") for r in rows] == [False, True, True, True]
    finally:
        await db.close()


async def test_pivot_model_hydration_and_no_aliasing() -> None:
    db, _ = await _make_db()
    try:
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        a2 = await model.create(Author, {"name": "Bob"}, db=db)
        role = await model.create(Role, {"name": "admin"}, db=db)
        await model.attach(a1, role, pivot={"assigned_by": "root"}, relation="roles", db=db)
        await model.attach(a2, role, pivot={"assigned_by": "owner"}, relation="roles", db=db)

        loaded = await model.query(AuthorWithPivotModel, db=db).with_("roles").order_by("id").get()
        assert loaded[0].roles is not None and loaded[1].roles is not None
        p1 = model.pivot(loaded[0].roles[0])
        p2 = model.pivot(loaded[1].roles[0])
        assert isinstance(p1, RolePivot) and p1.assigned_by == "root"
        assert isinstance(p2, RolePivot) and p2.assigned_by == "owner"
    finally:
        await db.close()


async def test_load_missing_skips_loaded_none_and_dotted_children() -> None:
    db, events = await _make_db()
    try:
        a = await model.create(Author, {"name": "Solo"}, db=db)
        p = await model.create(Post, {"author_id": a.id, "title": "P1"}, db=db)
        loaded_a = await model.query(Author, db=db).with_("profile", "posts").find_or_fail(a.id)
        assert loaded_a.profile is None and loaded_a.relation_loaded("profile")

        events.clear()
        await model.load_missing(loaded_a, "profile", "posts", db=db)
        assert events == []

        await model.load_missing(loaded_a, "posts.author", db=db)
        assert len(events) == 1
        assert loaded_a.posts is not None and loaded_a.posts[0].author is not None
        assert loaded_a.posts[0].author.id == a.id

        # Already loaded now; second call emits 0 queries.
        events.clear()
        await model.load_missing(loaded_a, "posts.author", db=db)
        assert events == []
        await model.load_where(p, "author", lambda q: q.where("name", "Nobody"), db=db)
        assert p.author is None and p.relation_loaded("author")
    finally:
        await db.close()


async def test_app_morph_map_and_fallback_alias() -> None:
    def api(router: Router) -> None:
        async def demo(r: Request) -> Response:
            del r
            a = await model.create(Author, {"name": "Ada"})
            post = await model.create(Post, {"author_id": a.id, "title": "Mapped"})
            video = await model.create(Video, {"title": "Clip"})
            c1 = await model.create_related(post, Comment, {"body": "On post"}, relation="comments")
            c2 = await model.create_related(
                video, Comment, {"body": "On video"}, relation="comments"
            )
            await model.load(c1, "commentable")
            return json_response(
                {
                    "c1_type": c1.commentable_type,
                    "c2_type": c2.commentable_type,
                    "c1_title": c1.commentable.title,
                }
            )

        router.get("/demo", demo)

    opts = Options(
        env=read_testing_env(),
        routes=Routes(api=api),
        morphs={"post": Post},  # Video falls back to table name "c_videos".
    )
    async with TestClient(App(opts)) as client:
        await create_contract_schema(client.app.db)
        res = await client.get("/api/demo")
        res.assert_ok().assert_json(
            {"c1_type": "post", "c2_type": "c_videos", "c1_title": "Mapped"}
        )


async def test_has_count_operators_and_related_and_json() -> None:
    db, _ = await _make_db()
    try:
        a0 = await model.create(Author, {"name": "Zero"}, db=db)
        a1 = await model.create(Author, {"name": "One"}, db=db)
        a2 = await model.create(Author, {"name": "Two"}, db=db)
        await model.create(Post, {"author_id": a1.id, "title": "Only"}, db=db)
        await model.create(Post, {"author_id": a2.id, "title": "First"}, db=db)
        await model.create(Post, {"author_id": a2.id, "title": "Second"}, db=db)

        q = model.query(Author, db=db).order_by("id")
        assert [a.id for a in await q.has_count_where("posts", "=", 0).get()] == [a0.id]
        assert [a.id for a in await q.has_count_where("posts", "<", 2).get()] == [a0.id, a1.id]
        assert [a.id for a in await q.has_count_where("posts", "<=", 1).get()] == [a0.id, a1.id]
        assert [a.id for a in await q.has_count_where("posts", ">", 1).get()] == [a2.id]
        assert [a.id for a in await q.has_count_where("posts", "!=", 1).get()] == [a0.id, a2.id]
        assert [a.id for a in await q.has("posts").get()] == [a1.id, a2.id]
        assert [a.id for a in await q.doesnt_have("posts").get()] == [a0.id]

        # related() across BelongsTo, HasMany, BelongsToMany, HasManyThrough, MorphMany.
        assert await model.related(a2, Post, relation="posts", db=db).count() == 2
        tag = await model.create(Tag, {"name": "web"}, db=db)
        p2 = await model.related(a2, Post, relation="posts", db=db).first_or_fail()
        await model.attach(p2, tag, relation="tags", db=db)
        assert [t.name for t in await model.related(p2, Tag, db=db).get()] == ["web"]

        proj = await model.create(Project, {"name": "Proj"}, db=db)
        env = await model.create(Env, {"country_id": proj.id, "name": "prod"}, db=db)
        await model.create(Deploy, {"env_id": env.id, "sha": "abc"}, db=db)
        assert [d.sha for d in await model.related(proj, relation="deploys", db=db).get()] == [
            "abc"
        ]

        # sync(detaching=False) keeps existing links.
        r1 = await model.create(Role, {"name": "r1"}, db=db)
        r2 = await model.create(Role, {"name": "r2"}, db=db)
        await model.attach(a0, r1, relation="roles", db=db)
        res = await model.sync(a0, [r2], detaching=False, relation="roles", db=db)
        assert res == {"attached": [r2.id], "detached": [], "updated": []}
        assert await model.related(a0, Role, db=db).count() == 2

        # JSON serialization: unloaded omitted; loaded None -> null.
        fresh_a0 = await model.find_or_fail(Author, a0.id, db=db)
        raw_unloaded = decode_json(encode_json_str(fresh_a0))
        assert "profile" not in raw_unloaded and "posts" not in raw_unloaded
        await model.load(fresh_a0, "profile", db=db)
        raw_loaded = decode_json(encode_json_str(fresh_a0))
        assert "profile" in raw_loaded and raw_loaded["profile"] is None

        # resolve_relation error cases.
        with pytest.raises(ValueError, match="no relationship"):
            model.resolve_relation(Author, relation="nonexistent")
        with pytest.raises(ValueError, match="Ambiguous"):
            model.resolve_relation(Author, Post)
    finally:
        await db.close()
