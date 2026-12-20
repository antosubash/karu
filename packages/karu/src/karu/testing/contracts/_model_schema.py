"""Shared schema, model dataclasses, and factories for Karu model contract tests."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from karu import model
from karu.db import DB
from karu.factory import Factory
from karu.migrate import Migration
from karu.schema import Schema

__all__ = [
    "Author",
    "Comment",
    "Deploy",
    "Env",
    "Post",
    "Profile",
    "Project",
    "Role",
    "Tag",
    "Video",
    "author_factory",
    "contract_migrations",
    "create_contract_schema",
]


@model.dataclass(kw_only=True, slots=True, table="c_authors")
class Author(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    country_id: int | None = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    profile: Annotated[Any, model.HasOne()] = None
    posts: Annotated[Any, model.HasMany()] = None
    latest_post: Annotated[Any, model.HasOneOfMany(order_by="id", direction="desc")] = None
    roles: Annotated[
        Any,
        model.BelongsToMany(
            table="c_author_role",
            foreign_pivot_key="author_id",
            related_pivot_key="role_id",
            pivot_columns=("assigned_by",),
        ),
    ] = None


@model.dataclass(kw_only=True, slots=True, table="c_profiles")
class Profile(model.Model):
    id: Annotated[int | None, model.pk()] = None
    author_id: int
    bio: str
    author: Annotated[Author | None, model.BelongsTo()] = None


@model.dataclass(kw_only=True, slots=True, table="c_posts")
class Post(model.Model):
    id: Annotated[int | None, model.pk()] = None
    author_id: int
    title: str
    status: str = "draft"
    views: int = 0
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None
    author: Annotated[Author | None, model.BelongsTo()] = None
    comments: Annotated[Any, model.MorphMany(morph_name="commentable")] = None
    tags: Annotated[
        Any,
        model.MorphToMany(
            morph_name="taggable",
            table="c_taggables",
            foreign_pivot_key="taggable_id",
            related_pivot_key="tag_id",
            type_column="taggable_type",
        ),
    ] = None


@model.dataclass(kw_only=True, slots=True, table="c_videos")
class Video(model.Model):
    id: Annotated[int | None, model.pk()] = None
    title: str
    comments: Annotated[Any, model.MorphMany(morph_name="commentable")] = None
    tags: Annotated[
        Any,
        model.MorphToMany(
            morph_name="taggable",
            table="c_taggables",
            foreign_pivot_key="taggable_id",
            related_pivot_key="tag_id",
            type_column="taggable_type",
        ),
    ] = None


@model.dataclass(kw_only=True, slots=True, table="c_comments")
class Comment(model.Model):
    id: Annotated[int | None, model.pk()] = None
    body: str
    commentable_type: str
    commentable_id: int
    commentable: Annotated[Any, model.MorphTo()] = None


@model.dataclass(kw_only=True, slots=True, table="c_roles")
class Role(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str


@model.dataclass(kw_only=True, slots=True, table="c_tags")
class Tag(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str


@model.dataclass(kw_only=True, slots=True, table="c_envs")
class Env(model.Model):
    id: Annotated[int | None, model.pk()] = None
    country_id: int
    name: str
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None


@model.dataclass(kw_only=True, slots=True, table="c_deploys")
class Deploy(model.Model):
    id: Annotated[int | None, model.pk()] = None
    env_id: int
    sha: str


@model.dataclass(kw_only=True, slots=True, table="c_projects")
class Project(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    deploys: Annotated[
        list[Deploy] | None,
        model.HasManyThrough(
            target=Deploy, through=Env, first_key="country_id", second_key="env_id"
        ),
    ] = None
    primary_deploy: Annotated[
        Deploy | None,
        model.HasOneThrough(
            target=Deploy, through=Env, first_key="country_id", second_key="env_id"
        ),
    ] = None


# Patch forward targets on classes defined before their targets.
def _finalize_specs() -> None:
    from types import MappingProxyType

    for cls, overrides in (
        (
            Author,
            {
                "profile": model.HasOne(target=Profile),
                "posts": model.HasMany(target=Post),
                "latest_post": model.HasOneOfMany(target=Post, order_by="id", direction="desc"),
                "roles": model.BelongsToMany(
                    target=Role,
                    table="c_author_role",
                    foreign_pivot_key="author_id",
                    related_pivot_key="role_id",
                    pivot_columns=("assigned_by",),
                ),
            },
        ),
        (Profile, {"author": model.BelongsTo(target=Author)}),
        (
            Post,
            {
                "author": model.BelongsTo(target=Author),
                "comments": model.MorphMany(target=Comment, morph_name="commentable"),
                "tags": model.MorphToMany(
                    target=Tag,
                    morph_name="taggable",
                    table="c_taggables",
                    foreign_pivot_key="taggable_id",
                    related_pivot_key="tag_id",
                    type_column="taggable_type",
                ),
            },
        ),
        (
            Video,
            {
                "comments": model.MorphMany(target=Comment, morph_name="commentable"),
                "tags": model.MorphToMany(
                    target=Tag,
                    morph_name="taggable",
                    table="c_taggables",
                    foreign_pivot_key="taggable_id",
                    related_pivot_key="tag_id",
                    type_column="taggable_type",
                ),
            },
        ),
    ):
        spec = model.model_spec(cls)
        merged = {**spec.relation_fields, **overrides}
        cls.__karu_model_spec__ = __import__("dataclasses").replace(  # type: ignore[attr-defined]
            spec, relation_fields=MappingProxyType(merged)
        )


_finalize_specs()


def author_factory() -> Factory[Author]:
    return Factory.for_model(Author, lambda fake: {"name": fake.name()})


async def create_contract_schema(db: DB) -> None:
    s = Schema(db)
    await s.create("c_countries", lambda t: (t.id(), t.string("name", 80)))
    await s.create(
        "c_authors",
        lambda t: (
            t.id(),
            t.string("name", 120),
            t.integer("country_id").nullable(),
            t.timestamp_tz("deleted_at").nullable(),
        ),
    )
    await s.create("c_profiles", lambda t: (t.id(), t.integer("author_id"), t.string("bio", 200)))
    await s.create(
        "c_posts",
        lambda t: (
            t.id(),
            t.integer("author_id"),
            t.string("title", 120),
            t.string("status", 30).default("draft"),
            t.integer("views").default(0),
            t.timestamp_tz("deleted_at").nullable(),
        ),
    )
    await s.create("c_videos", lambda t: (t.id(), t.string("title", 120)))
    await s.create(
        "c_comments",
        lambda t: (
            t.id(),
            t.string("body", 200),
            t.string("commentable_type", 50),
            t.integer("commentable_id"),
        ),
    )
    await s.create("c_roles", lambda t: (t.id(), t.string("name", 80)))
    await s.create(
        "c_author_role",
        lambda t: (
            t.integer("author_id"),
            t.integer("role_id"),
            t.string("assigned_by", 80).nullable(),
        ),
    )
    await s.create("c_tags", lambda t: (t.id(), t.string("name", 80)))
    await s.create(
        "c_taggables",
        lambda t: (t.string("taggable_type", 50), t.integer("taggable_id"), t.integer("tag_id")),
    )
    await s.create(
        "c_envs",
        lambda t: (
            t.id(),
            t.integer("country_id"),
            t.string("name", 80),
            t.timestamp_tz("deleted_at").nullable(),
        ),
    )
    await s.create("c_deploys", lambda t: (t.id(), t.integer("env_id"), t.string("sha", 40)))
    await s.create("c_projects", lambda t: (t.id(), t.string("name", 80)))


def contract_migrations() -> tuple[Migration, ...]:
    async def _up(s: Schema) -> None:
        del s

    async def _setup(s: Schema) -> None:
        await create_contract_schema(s.db)

    del _up
    return (Migration(name="m20260101000001_phase2b_contracts", up=_setup),)
