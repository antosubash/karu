"""Deleting the app's records, and restoring them."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Base, Browser, User, app_options
from karu import db, orm
from karu.dates import now
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import record_queries
from sqlalchemy.orm import Mapped, mapped_column, relationship

from karu_admin import AdminPackage, Resource, anyone
from karu_admin.resources import sections_of
from karu_admin.rules import no_one


class Note(orm.SoftDeletes, Base):
    """Can be restored."""

    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    text: Mapped[str]
    author_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id"), default=None)


class Memo(Note):
    """Is in two tables, and what says that it is deleted is in the first."""

    __tablename__ = "memos"

    id: Mapped[int] = mapped_column(sa.ForeignKey("notes.id"), primary_key=True, init=False)


class Tag(Base):
    """Is gone when it is deleted, unless a label uses it."""

    __tablename__ = "tags"

    name: Mapped[str] = mapped_column(primary_key=True)
    secret: Mapped[str] = mapped_column(info=orm.HIDDEN, default="s3cr1")


class Shelf(Base):
    """Takes its books along."""

    __tablename__ = "shelves"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    library_id: Mapped[int] = mapped_column(sa.ForeignKey("libraries.id"))
    books: Mapped[list[Book]] = relationship(init=False, cascade="all, delete-orphan")
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "shelf"}  # noqa: RUF012


class Library(Base):
    __tablename__ = "libraries"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    shelves: Mapped[list[Shelf]] = relationship(init=False, cascade="all, delete-orphan")


class Book(orm.SoftDeletes, Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    shelf_id: Mapped[int] = mapped_column(sa.ForeignKey("shelves.id"))


class Animal(Base):
    __tablename__ = "animals"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "animal"}  # noqa: RUF012


class Dog(orm.SoftDeletes, Animal):
    __mapper_args__ = {"polymorphic_identity": "dog"}  # noqa: RUF012


class Label(Base):
    __tablename__ = "labels"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    tag: Mapped[str] = mapped_column(sa.ForeignKey("tags.name"))


class Clipping(orm.SoftDeletes, Base):
    """Loads its note with a query that repeats its own, with DISTINCT."""

    __tablename__ = "clippings"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    note_id: Mapped[int] = mapped_column(sa.ForeignKey("notes.id"))
    note: Mapped[Note] = relationship(lazy="subquery", init=False)


def _define_notes(t: Blueprint) -> None:
    t.id()
    t.string("text")
    t.foreign_id("author_id").nullable()
    t.index("text", name="one_text", unique=True, where="deleted_at IS NULL")
    t.soft_deletes_tz()


def _define_tags(t: Blueprint) -> None:
    t.string("name").primary()
    t.string("secret")


def _define_memos(t: Blueprint) -> None:
    t.id()
    t.foreign("id", "notes", "id")


def _define_labels(t: Blueprint) -> None:
    t.id()
    t.string("tag")
    t.foreign("tag", "tags", "name")


def _define_clippings(t: Blueprint) -> None:
    t.id()
    t.foreign_id("note_id")
    t.soft_deletes_tz()


async def _create_tables(schema: Schema) -> None:
    await schema.create("notes", _define_notes)
    await schema.create("memos", _define_memos)
    await schema.create("tags", _define_tags)
    await schema.create("labels", _define_labels)
    await schema.create("clippings", _define_clippings)


TABLES = Migration(name="m4_create_notes", up=_create_tables)


@asynccontextmanager
async def _open(url: str, *resources: Resource[Any]) -> AsyncGenerator[Browser]:
    panel = AdminPackage(resources=resources, can_enter=anyone)
    options = app_options(panel, TABLES, DB_URL=url)
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
            session.add_all([Note(text="Milk"), Tag(name="a/b"), Tag(name="used")])
            await session.flush()
            session.add(Label(tag="used"))
        client.acting_as(ada)
        with client.without_csrf():
            yield client


async def _count(model: type[Any]) -> int:
    async with db.session() as session:
        return await session.scalar(sa.select(sa.func.count()).select_from(model)) or 0


async def test_someone_removes_the_note_at_the_same_moment(database: str) -> None:
    async def may_delete(_user: User, _note: Note) -> bool:
        async with db.session() as session:  # stands for someone else
            await session.execute(sa.text("DELETE FROM notes"))
        return True

    async with _open(database, Resource(Note, can_delete=may_delete)) as client:
        for action in ("delete", "restore"):
            done = await client.post(f"/admin/data/notes/{action}/1")
            done.assert_redirect("/admin/data/notes/show/1")
            async with db.session() as session:  # nothing was lost, and now it is a deleted one
                await session.execute(sa.text("UPDATE notes SET deleted_at = '2026-01-01'"))
                assert await session.scalar(sa.text("SELECT count(*) FROM notes")) == 1


@pytest.mark.parametrize("model", [Note, Memo])
async def test_only_one_of_two_people_deletes_and_restores_a_record(
    database: str, model: type[Note]
) -> None:
    resource = Resource(model, name="notes", can_delete=anyone)
    options = app_options(AdminPackage((resource,), can_enter=anyone), TABLES, DB_URL=database)
    async with Browser(options) as client:
        await client.app.migrator().run()  # each request needs a transaction of its own
        async with client.app.scope():
            async with db.session() as session:
                session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
                session.add(model(text="Milk"))
            client.acting_as(ada)
            with client.without_csrf():
                for action in ("delete", "restore"):
                    url = f"/admin/data/notes/{action}/1"
                    done = await asyncio.gather(*(client.post(url) for _person in range(2)))
                    assert sorted(response.status_code for response in done) == [303, 404]


async def test_a_note_is_deleted_and_restored(database: str) -> None:
    async with _open(database, Resource(Note, can_delete=anyone)) as client:
        page = (await client.get("/admin/data/notes/show/1")).assert_ok()
        page.assert_see('href="/admin/data/notes/delete/1"')
        page = await client.get("/admin/data/notes/delete/1")
        page.assert_see_text("You can restore it later").assert_see('name="_token"')
        done = await client.post("/admin/data/notes/delete/1")
        page = await client.get(done.assert_redirect("/admin/data/notes").headers["location"])
        page.assert_see_text("The record is deleted").assert_see_text("0 records")
        page.assert_dont_see("Milk")
        (await client.get("/admin/data/notes")).assert_dont_see("The record is deleted")
        assert await _count(Note) == 0

        page = await client.get("/admin/data/notes?deleted=1&q=milk")
        page.assert_see_text("1 record").assert_see("deleted=1&amp;sort=text")
        page = await client.get("/admin/data/notes?deleted=1&q=1")
        page.assert_see_text("1 record")
        page = await client.get("/admin/data/notes/show/1")
        page.assert_see('action="/admin/data/notes/restore/1"').assert_dont_see("/delete/")
        (await client.post("/admin/data/notes/delete/1")).assert_not_found()
        done = await client.post("/admin/data/notes/restore/1")
        page = await client.get(
            done.assert_redirect("/admin/data/notes/show/1").headers["location"]
        )
        page.assert_see_text("The record is restored")
        assert await _count(Note) == 1
        (await client.post("/admin/data/notes/restore/1")).assert_not_found()


async def test_a_record_that_loads_a_relation_by_subquery_is_locked(database: str) -> None:
    async with _open(database, Resource(Clipping, can_delete=anyone)) as client:
        async with db.session() as session:
            session.add(Clipping(note_id=1))
        for action, back in (("delete", ""), ("restore", "/show/1")):
            done = await client.post(f"/admin/data/clippings/{action}/1")
            done.assert_redirect(f"/admin/data/clippings{back}")
        assert await _count(Clipping) == 1


async def test_a_deleted_record_keeps_its_name_and_says_that_it_is_deleted(database: str) -> None:
    async with _open(database, Resource(Note, title=Note.text, can_delete=anyone)) as client:
        page = (await client.get("/admin/data/notes/show/1")).assert_ok()
        page.assert_dont_see("This record is deleted")
        (await client.post("/admin/data/notes/delete/1")).assert_redirect()
        page = (await client.get("/admin/data/notes/show/1")).assert_ok()
        page.assert_see("<h1>Milk</h1>").assert_see_text("This record is deleted")


@pytest.mark.parametrize(("restorable", "found"), [(True, "1 record"), (False, "0 records")])
async def test_a_search_among_deleted_records_names_only_what_may_be_seen(
    database: str, restorable: bool, found: str
) -> None:
    notes = Resource(Note, title=Note.text, can_delete=anyone if restorable else no_one)
    async with _open(database, notes, Resource(Clipping, can_delete=anyone)) as client:
        async with db.session() as session:
            session.add(Clipping(note_id=1))
        (await client.post("/admin/data/clippings/delete/1")).assert_redirect()
        async with db.session() as session:
            await session.execute(sa.update(Note).values(deleted_at=now()))
        page = (await client.get("/admin/data/clippings?deleted=1&q=Milk")).assert_ok()
        page.assert_see_text(found)


async def test_a_note_whose_text_was_used_again_stays_deleted(database: str) -> None:
    async with _open(database, Resource(Note, can_delete=anyone)) as client:
        (await client.post("/admin/data/notes/delete/1")).assert_redirect()
        async with db.session() as session:
            session.add(Note(text="Milk"))
        done = await client.post("/admin/data/notes/restore/1")
        page = await client.get(
            done.assert_redirect("/admin/data/notes/show/1").headers["location"]
        )
        page.assert_see_text("Another record has one of its values now").assert_see("/restore/1")
        assert await _count(Note) == 1


async def test_a_rule_can_query_a_relation(database: str) -> None:
    async def is_author(user: User, note: Note) -> bool:
        async with db.session(read_only=True) as session:
            author = await session.get(User, note.author_id) if note.author_id else None
        return author is not None and author.id == user.id

    notes = Resource(Note, can_delete=is_author)
    async with _open(database, notes) as client:
        async with db.session() as session:
            session.add(Note(text="Bread", author_id=1))
        (await client.get("/admin/data/notes/show/1")).assert_dont_see("/delete/")
        (await client.get("/admin/data/notes/show/2")).assert_see("/delete/2")
        (await client.post("/admin/data/notes/delete/2")).assert_redirect("/admin/data/notes")


@pytest.mark.parametrize(
    ("model", "problem"),
    [
        (Shelf, "a cascade would delete a Book for good"),
        (Library, "a cascade would delete a Book for good"),
        (Animal, "needs orm.SoftDeletes on Animal itself"),
    ],
)
def test_a_model_that_cannot_be_deleted_stops_the_start(model: type[Any], problem: str) -> None:
    sections_of([Resource(model)])
    with pytest.raises(ValueError, match=problem):
        sections_of([Resource(model, can_delete=anyone)])


async def test_a_tag_is_gone_unless_it_is_needed(database: str) -> None:
    async with _open(database, Resource(Tag, can_delete=anyone)) as client:
        (await client.get("/admin/data/tags")).assert_dont_see("deleted=1")
        page = await client.get("/admin/data/tags/delete/a%252Fb")
        page.assert_see_text("can't be undone").assert_dont_see("s3cr")
        action = re.search(r'action="(/admin/data/tags/[^"]+)"', page.text)
        assert action
        (await client.post(action[1])).assert_redirect("/admin/data/tags")
        assert await _count(Tag) == 1

        done = await client.post("/admin/data/tags/delete/used")
        page = await client.get(
            done.assert_redirect("/admin/data/tags/show/used").headers["location"]
        )
        page.assert_see_text("Other records still need this one")
        assert await _count(Tag) == 1
        (await client.post("/admin/data/tags/restore/used")).assert_not_found()


async def test_nothing_can_be_deleted_until_the_app_says_so(database: str) -> None:
    async with _open(database, Resource(Note), Resource(Tag)) as client:
        with record_queries(client) as queries:
            page = await client.get("/admin/data/tags/show/used")
        page.assert_dont_see("/delete/")
        assert "secret" not in " ".join(q.sql for q in queries)
        (await client.post("/admin/data/notes/delete/1")).assert_forbidden()
        async with db.session() as session:
            await session.delete(await session.get_one(Note, 1))
        page = await client.get("/admin/data/notes?deleted=1")
        page.assert_see_text("0 records").assert_dont_see("Current")
        (await client.get("/admin/data/notes/show/1")).assert_not_found()
        (await client.post("/admin/data/notes/restore/1")).assert_not_found()


async def test_a_rule_sees_the_user_and_the_record(database: str) -> None:
    async def rule(user: User, note: Note) -> bool:
        return user.name == "Ada" and note.text != "Milk"

    async with _open(database, Resource(Note, can_delete=rule)) as client:
        async with db.session() as session:
            session.add(Note(text="Bread"))
        (await client.get("/admin/data/notes/show/1")).assert_ok().assert_dont_see("/delete/")
        (await client.post("/admin/data/notes/delete/1")).assert_forbidden()
        (await client.get("/admin/data/notes/show/2")).assert_see("/delete/2")
        (await client.post("/admin/data/notes/delete/2")).assert_redirect()
        assert await _count(Note) == 1


@pytest.mark.parametrize("action", ["delete", "restore"])
async def test_who_cannot_see_a_model_cannot_change_it(database: str, action: str) -> None:
    note = Resource(Note, can_view=lambda user: False, can_delete=anyone)
    async with _open(database, note) as client:
        (await client.post(f"/admin/data/notes/{action}/1")).assert_forbidden()
        assert await _count(Note) == 1


async def test_the_page_says_beforehand_that_the_delete_can_be_refused(database: str) -> None:
    async with _open(database, Resource(Tag, can_delete=anyone)) as client:
        page = await client.get("/admin/data/tags/delete/used")
        page.assert_see_text("If other records still need this one, it isn't deleted.")
