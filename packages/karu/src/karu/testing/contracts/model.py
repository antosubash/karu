"""Reusable cross-DB contract suite for Karu Phase 2b models and relationships."""

from __future__ import annotations

from types import MappingProxyType

from karu import model
from karu._internal.json import decode_json, encode_json_str
from karu.db import DB
from karu.seed import SeedRunner, seeder
from karu.testing.contracts._helpers import require_capability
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
    author_factory,
    contract_migrations,
)
from karu.testing.refresh import RefreshDatabase

__all__ = [
    "contract_model_aggregates_and_writes",
    "contract_model_crud_and_refresh",
    "contract_model_morphs_and_json",
    "contract_model_relationships",
]

_MORPHS = MappingProxyType({"post": Post, "video": Video})


async def contract_model_crud_and_refresh(db: DB) -> None:
    """Verify Model CRUD, soft deletes, pagination, Factory, Seeder, and RefreshDatabase."""
    async with RefreshDatabase(db, migrations=contract_migrations()) as tx:
        require_capability(tx.as_committed is True, "expected tx.as_committed=True")
        require_capability(tx.statement_savepoints is True, "expected tx.statement_savepoints=True")
        ran = await SeedRunner(
            db, (seeder("authors", lambda d: author_factory().count(2).create_many(db=d)),)
        ).run()
        require_capability(ran == ["authors"], f"unexpected seeders ran: {ran}")
        created = await model.create(Author, {"name": "Ada"}, db=db)
        require_capability(created.id is not None, "created Author missing id")
        fetched = await model.find_or_fail(Author, created.id, db=db)
        require_capability(fetched.name == "Ada", "fetched name mismatch")
        updated = await model.update(fetched, {"name": "Ada L."}, db=db)
        require_capability(updated.name == "Ada L.", "updated name mismatch")
        require_capability(await model.delete(updated, db=db) is True, "soft delete failed")
        require_capability(
            await model.find(Author, created.id, db=db) is None, "soft-deleted row visible"
        )
        require_capability(
            await model.query(Author, db=db).only_trashed().count() == 1, "only_trashed != 1"
        )
        restored = await model.restore(updated, db=db)
        require_capability(restored.deleted_at is None, "restore did not clear deleted_at")
        page = await model.query(Author, db=db).order_by("id").paginate(page=1, per_page=2)
        require_capability(page.total == 3 and len(page.items) == 2, "unexpected pagination result")
    require_capability(
        await model.query(Author, db=db).with_trashed().count() == 0, "RefreshDatabase leaked"
    )


async def contract_model_relationships(db: DB) -> None:
    """Verify BelongsTo/HasOne/HasMany/HasOneOfMany/BelongsToMany/Through and load_missing."""
    async with RefreshDatabase(db, migrations=contract_migrations()):
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        a2 = await model.create(Author, {"name": "Bob"}, db=db)
        await model.create(Profile, {"author_id": a1.id, "bio": "Writer"}, db=db)
        p1 = await model.create(
            Post, {"author_id": a1.id, "title": "First", "status": "published", "views": 10}, db=db
        )
        p2 = await model.create(
            Post, {"author_id": a1.id, "title": "Second", "status": "draft", "views": 30}, db=db
        )
        r_admin = await model.create(Role, {"name": "admin"}, db=db)
        await model.attach(a1, r_admin, pivot={"assigned_by": "system"}, relation="roles", db=db)
        authors = await (
            model.query(Author, db=db)
            .with_("profile", "posts", "latest_post", "roles")
            .order_by("id")
            .get()
        )
        require_capability(
            authors[0].profile is not None and authors[0].profile.bio == "Writer",
            "profile mismatch",
        )
        require_capability(
            authors[1].profile is None and authors[1].relation_loaded("profile"),
            "loaded None profile missing flag",
        )
        require_capability(
            authors[0].posts is not None and [p.id for p in authors[0].posts] == [p1.id, p2.id],
            "posts mismatch",
        )
        require_capability(
            authors[0].latest_post is not None and authors[0].latest_post.id == p2.id,
            "latest_post mismatch",
        )
        require_capability(
            authors[0].roles is not None
            and model.pivot(authors[0].roles[0]) == {"assigned_by": "system"},
            "pivot mismatch",
        )
        queries: list[str] = []
        db.on_query(lambda ev: queries.append(ev.sql))
        await model.load_missing(authors[1], "profile", db=db)
        require_capability(queries == [], f"load_missing re-queried loaded None: {queries}")
        proj = await model.create(Project, {"name": "Karu"}, db=db)
        env_live = await model.create(Env, {"country_id": proj.id, "name": "prod"}, db=db)
        env_dead = await model.create(Env, {"country_id": proj.id, "name": "old"}, db=db)
        await model.create(Deploy, {"env_id": env_live.id, "sha": "aaa"}, db=db)
        await model.create(Deploy, {"env_id": env_dead.id, "sha": "bbb"}, db=db)
        await model.delete(env_dead, db=db)
        loaded_proj = await (
            model.query(Project, db=db).with_("deploys", "primary_deploy").find_or_fail(proj.id)
        )
        require_capability(
            loaded_proj.deploys is not None and [d.sha for d in loaded_proj.deploys] == ["aaa"],
            "HasManyThrough mismatch",
        )
        require_capability(
            loaded_proj.primary_deploy is not None and loaded_proj.primary_deploy.sha == "aaa",
            "HasOneThrough mismatch",
        )
        post_w_author = await model.query(Post, db=db).with_("author").find_or_fail(p1.id)
        require_capability(
            post_w_author.author is not None and post_w_author.author.name == "Alice",
            "BelongsTo author mismatch",
        )
        require_capability(
            await model.query(Post, db=db).where_belongs_to(a2).count() == 0, "wbt a2 != 0"
        )
        require_capability(
            await model.query(Post, db=db).where_belongs_to(a1).count() == 2, "wbt a1 != 2"
        )


async def contract_model_aggregates_and_writes(db: DB) -> None:
    """Verify existence predicates, with_required, aggregates, and M2M pivot writes."""
    async with RefreshDatabase(db, migrations=contract_migrations()):
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        a2 = await model.create(Author, {"name": "Bob"}, db=db)
        await model.create(
            Post, {"author_id": a1.id, "title": "P1", "status": "published", "views": 10}, db=db
        )
        await model.create(
            Post, {"author_id": a1.id, "title": "P2", "status": "published", "views": 20}, db=db
        )
        await model.create(
            Post, {"author_id": a1.id, "title": "P3", "status": "draft", "views": 30}, db=db
        )

        def pub_only(q: model.ModelQuery[Post]) -> model.ModelQuery[Post]:
            return q.where("status", "published")

        require_capability(
            [a.id for a in await model.query(Author, db=db).has_where("posts", pub_only).get()]
            == [a1.id],
            "has_where mismatch",
        )
        require_capability(
            [
                a.id
                for a in await model.query(Author, db=db).doesnt_have_where("posts", pub_only).get()
            ]
            == [a2.id],
            "doesnt_have_where mismatch",
        )
        require_capability(
            [a.id for a in await model.query(Author, db=db).has_count_where("posts", ">=", 3).get()]
            == [a1.id],
            "has_count_where >= 3 mismatch",
        )
        require_capability(
            [a.id for a in await model.query(Author, db=db).has_count_where("posts", "=", 0).get()]
            == [a2.id],
            "has_count_where = 0 mismatch",
        )
        req = await model.query(Author, db=db).with_required_where("posts", pub_only).get()
        require_capability(
            len(req) == 1 and req[0].id == a1.id and len(req[0].posts or []) == 2,
            "with_required_where mismatch",
        )
        agged = await (
            model.query(Author, db=db)
            .with_count("posts")
            .with_count_where("posts", pub_only, as_="pub_count")
            .with_sum("posts", "views")
            .with_avg("posts", "views")
            .with_min("posts", "views")
            .with_max("posts", "views")
            .with_exists("posts")
            .order_by("id")
            .get()
        )
        require_capability(model.aggregate(agged[0], "posts_count") == 3, "posts_count != 3")
        require_capability(model.aggregate(agged[0], "pub_count") == 2, "pub_count != 2")
        require_capability(model.aggregate(agged[0], "posts_views_sum") == 60, "sum != 60")
        require_capability(
            float(model.aggregate(agged[0], "posts_views_avg")) == 20.0, "avg != 20.0"
        )
        require_capability(model.aggregate(agged[0], "posts_views_min") == 10, "min != 10")
        require_capability(model.aggregate(agged[0], "posts_views_max") == 30, "max != 30")
        require_capability(model.aggregate(agged[0], "posts_exists") is True, "exists != True")
        require_capability(model.aggregate(agged[1], "posts_count") == 0, "default count != 0")
        require_capability(
            model.aggregate(agged[1], "posts_views_sum") is None, "default sum != None"
        )
        require_capability(
            model.aggregate(agged[1], "posts_exists") is False, "default exists != False"
        )
        r1 = await model.create(Role, {"name": "reader"}, db=db)
        r2 = await model.create(Role, {"name": "editor"}, db=db)
        require_capability(
            await model.attach(a1, {r1.id: {"assigned_by": "a"}}, relation="roles", db=db) == 1,
            "attach != 1",
        )
        require_capability(
            await model.attach_missing(
                a1, [r1.id, r2.id], pivot={"assigned_by": "b"}, relation="roles", db=db
            )
            == 1,
            "attach_missing != 1",
        )
        require_capability(
            await model.update_join_row(a1, r1, {"assigned_by": "c"}, relation="roles", db=db) == 1,
            "update_join_row != 1",
        )
        synced = await model.sync(a1, {r1.id: {"assigned_by": "d"}}, relation="roles", db=db)
        require_capability(
            synced == {"attached": [], "detached": [r2.id], "updated": [r1.id]},
            f"sync mismatch: {synced}",
        )
        toggled = await model.toggle(a1, [r1.id, r2.id], relation="roles", db=db)
        require_capability(
            toggled == {"attached": [r2.id], "detached": [r1.id]},
            f"toggle mismatch: {toggled}",
        )
        require_capability(await model.detach(a1, relation="roles", db=db) == 1, "detach != 1")


async def contract_model_morphs_and_json(db: DB) -> None:
    """Verify MorphTo/MorphMany/MorphToMany and JSON unloaded vs loaded-None serialization."""
    async with RefreshDatabase(db, migrations=contract_migrations()):
        a1 = await model.create(Author, {"name": "Alice"}, db=db)
        post = await model.create(Post, {"author_id": a1.id, "title": "Hello"}, db=db)
        video = await model.create(Video, {"title": "Clip"}, db=db)
        await model.create_related(
            post, Comment, {"body": "Nice post"}, relation="comments", db=db, morphs=_MORPHS
        )
        await model.create_related(
            video, Comment, {"body": "Nice clip"}, relation="comments", db=db, morphs=_MORPHS
        )
        comments = await model.load_many(
            await model.query(Comment, db=db).order_by("id").get(),
            "commentable",
            db=db,
            morphs=_MORPHS,
        )
        require_capability(
            isinstance(comments[0].commentable, Post) and comments[0].commentable.title == "Hello",
            "morph commentable Post mismatch",
        )
        require_capability(
            isinstance(comments[1].commentable, Video) and comments[1].commentable.title == "Clip",
            "morph commentable Video mismatch",
        )
        tag = await model.create(Tag, {"name": "python"}, db=db)
        await model.attach(post, tag, relation="tags", db=db, morphs=_MORPHS)
        await model.load(post, "tags", "comments", db=db, morphs=_MORPHS)
        require_capability(
            post.tags is not None and [t.name for t in post.tags] == ["python"],
            "MorphToMany mismatch",
        )
        require_capability(
            post.comments is not None and [c.body for c in post.comments] == ["Nice post"],
            "MorphMany mismatch",
        )
        unloaded_author = await model.find_or_fail(Author, a1.id, db=db)
        unloaded_json = decode_json(encode_json_str(unloaded_author))
        require_capability(
            "profile" not in unloaded_json and "posts" not in unloaded_json,
            "unloaded relation leaked into JSON",
        )
        await model.load(unloaded_author, "profile", db=db)
        loaded_json = decode_json(encode_json_str(unloaded_author))
        require_capability(
            "profile" in loaded_json and loaded_json["profile"] is None,
            "loaded None relation missing from JSON",
        )
