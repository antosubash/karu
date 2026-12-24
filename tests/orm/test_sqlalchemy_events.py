"""Events and hook methods of ``karu.orm`` models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    object_session,
    relationship,
    selectinload,
)

from karu import App, Options, orm
from karu._internal.json import SecretStr
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.crypt.encrypter import generate_key
from karu.db import DB, open_db
from karu.schema import Blueprint, Schema

EVENTS = (
    *(orm.Creating, orm.Created, orm.Updating, orm.Updated, orm.Saving, orm.Saved),
    *(orm.Deleting, orm.Deleted, orm.Restoring, orm.Restored),
)


class Base(orm.Model, DeclarativeBase):
    pass


class User(orm.SoftDeletes, Base):
    __tablename__ = "event_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    slug: Mapped[str] = mapped_column(init=False, default="")
    notes: Mapped[list[Note]] = relationship(init=False, cascade="all, delete-orphan")

    def before_create(self) -> None:
        self.slug = self.name.lower()

    async def before_update(self) -> None:
        self.slug = self.name.lower()


class Note(Base):
    __tablename__ = "event_notes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    text: Mapped[str]
    user_id: Mapped[int | None] = mapped_column(sa.ForeignKey("event_users.id"), default=None)


class Owner(Base):
    __tablename__ = "event_owners"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    total: Mapped[int] = mapped_column(default=0)
    items: Mapped[list[Item]] = relationship(
        init=False, back_populates="owner", cascade="all, delete-orphan"
    )
    label: Mapped[Label | None] = relationship(init=False)


class Item(Base):
    __tablename__ = "event_items"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    owner_id: Mapped[int | None] = mapped_column(sa.ForeignKey("event_owners.id"), init=False)
    owner: Mapped[Owner | None] = relationship(default=None, back_populates="items")


class Label(Base):
    __tablename__ = "event_labels"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    owner_id: Mapped[int | None] = mapped_column(sa.ForeignKey("event_owners.id"), init=False)


def _owners(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.integer("total")


def _owned(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.big_integer("owner_id").nullable()


def _users(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.string("slug")
    t.soft_deletes_tz()


def _notes(t: Blueprint) -> None:
    t.id()
    t.string("text").unique()
    t.big_integer("user_id").nullable()


@pytest.fixture
async def app(db_url: str) -> AsyncIterator[App]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("event_users", _users)
        await Schema(db).create("event_notes", _notes)
        await Schema(db).create("event_owners", _owners)
        await Schema(db).create("event_items", _owned)
        await Schema(db).create("event_labels", _owned)
        app = App(Options(env=read_testing_env({"APP_KEY": generate_key()}), db=db))
        async with app.scope():
            yield app
    finally:
        await db.close()


def _db(app: App) -> DB:
    assert app.db is not None
    return app.db


def _listen(app: App, *, after_commit: bool = False) -> list[str]:
    seen: list[str] = []

    def note(event: Any) -> None:
        name = getattr(event.model, "name", None) or event.model.text
        seen.append(f"{type(event).__name__}:{name}")

    for event_type in EVENTS:
        app.events.listen(event_type, note, after_commit=after_commit)
    return seen


async def test_each_change_sends_its_events_and_calls_its_hooks(app: App) -> None:
    seen, committed = _listen(app), _listen(app, after_commit=True)
    async with _db(app).session() as s:
        user = User(name="Lin")
        s.add(user)
        await s.flush()
        assert user.slug == "lin"
        user.name = "Mei"
        await s.flush()
        await s.delete(user)
        await s.flush()
        user.deleted_at = None
        await s.flush()
        assert committed == []
        await orm.force_delete(s, user)
    assert seen == [
        *("Creating:Lin", "Saving:Lin", "Created:Lin", "Saved:Lin"),
        *("Updating:Mei", "Saving:Mei", "Updated:Mei", "Saved:Mei"),
        *("Deleting:Mei", "Deleted:Mei", "Restoring:Mei", "Restored:Mei"),
        *("Deleting:Mei", "Deleted:Mei"),
    ]
    assert user.slug == "mei"
    assert [entry.split(":")[0] for entry in committed] == [e.split(":")[0] for e in seen]


async def test_listeners_can_use_the_database_and_add_models(app: App) -> None:
    db = _db(app)

    async def welcome(event: orm.Created) -> None:
        if isinstance(event.model, User):
            assert await db.table("event_users").where("id", event.model.id).count() == 1
            async with db.session() as inner:
                inner.add(Note(text="welcome", user_id=event.model.id))

    def add_note(event: orm.Creating) -> None:
        if isinstance(event.model, User):
            session = object_session(event.model)
            assert session is not None
            session.add(Note(text="made before"))

    app.events.listen(orm.Created, welcome)
    app.events.listen(orm.Creating, add_note)
    seen = _listen(app)
    async with db.session() as s:
        s.add(User(name="Lin"))
    assert set(await db.table("event_notes").pluck("text")) == {"welcome", "made before"}
    assert "Creating:made before" in seen


async def test_unchanged_and_rolled_back_models(app: App) -> None:
    db = _db(app)
    async with db.session() as s:
        s.add(User(name="Lin"))
    seen, committed = _listen(app), _listen(app, after_commit=True)
    async with db.session() as s:
        user = (await s.scalars(sa.select(User))).one()
        user.name = "Lin"
    assert seen == []
    with pytest.raises(RuntimeError, match="stop"):
        async with db.session() as s:
            s.add(User(name="Mei"))
            await s.flush()
            raise RuntimeError("stop")
    assert "Created:Mei" in seen
    assert committed == []


async def test_a_listener_can_refuse_a_change(app: App) -> None:
    def refuse(event: orm.Saving) -> None:
        raise ValueError("not this one")

    app.events.listen(orm.Saving, refuse)
    with pytest.raises(ValueError, match="not this one"):
        async with _db(app).session() as s:
            s.add(User(name="Lin"))
    assert await _db(app).table("event_users").count() == 0


async def test_rows_that_a_relation_lets_go_of_send_events(app: App) -> None:
    async with _db(app).session() as s:
        user = User(name="Lin")
        user.notes = [Note(text="a"), Note(text="b")]
        s.add(user)
    seen = _listen(app)
    async with _db(app).session() as s:
        query = sa.select(User).options(selectinload(User.notes))
        user = (await s.scalars(query)).one()
        user.notes.pop()
    assert seen == ["Deleting:b", "Deleted:b"]
    async with _db(app).session() as s:
        await orm.force_delete(s, await s.get_one(User, user.id))
    assert sorted(seen[2:]) == ["Deleted:Lin", "Deleted:a", "Deleting:Lin", "Deleting:a"]


async def test_muted_models_send_nothing(app: App) -> None:
    seen = _listen(app)
    with orm.muted(User):
        async with _db(app).session() as s:
            user = User(name="Lin")
            s.add_all([user, Note(text="heard")])
    assert user.slug == ""
    assert {entry.split(":")[1] for entry in seen} == {"heard"}


async def test_only_rows_that_change_send_events(app: App) -> None:
    db = _db(app)
    async with db.session() as s:
        ann, bob = Owner(name="Ann"), Owner(name="Bob")
        s.add_all([ann, bob, Item(name="a", owner=ann), Item(name="b", owner=ann)])
        s.add_all([Label(name="new"), User(name="Lin"), Note(text="n")])

    def count(event: orm.Deleting) -> None:
        if isinstance(event.model, Item):
            ann.total = 1

    app.events.listen(orm.Deleting, count)
    seen = _listen(app)
    loaded = [selectinload(Owner.items), selectinload(Owner.label)]
    async with db.session() as s:
        ann = await s.get_one(Owner, ann.id, options=loaded)
        ann.items.pop()  # both sides know this relation
    assert [e for e in seen if e.endswith(":b")] == ["Deleting:b", "Deleted:b"]
    assert await db.table("event_owners").where("id", ann.id).value("total") == 1

    seen.clear()
    async with db.session() as s:
        ann = await s.get_one(Owner, ann.id, options=loaded)
        ann.label = (await s.scalars(sa.select(Label))).one()
        user = (await s.scalars(sa.select(User).options(selectinload(User.notes)))).one()
        user.notes.append((await s.scalars(sa.select(Note))).one())
    assert {entry.split(":")[1] for entry in seen} == {"new", "n"}
    assert "Updated:n" in seen


async def test_a_change_can_be_of_two_kinds_or_turn_into_another(app: App) -> None:
    db = _db(app)
    async with db.session() as s:
        s.add_all([User(name="Lin"), Note(text="gone")])

    def remove(event: orm.Updating) -> None:
        if isinstance(event.model, Note):
            session = object_session(event.model)
            assert session is not None
            session.delete(event.model)

    app.events.listen(orm.Updating, remove)
    seen = _listen(app)
    async with db.session() as s:
        user = (await s.scalars(sa.select(User))).one()
        user.name = "Lee"
        await s.delete(user)
        await s.flush()
        assert seen[-3:] == ["Updated:Lee", "Saved:Lee", "Deleted:Lee"]
        seen.clear()
        user.deleted_at = None
        user.name = "Mei"
    assert user.slug == "mei"
    assert seen[-3:] == ["Restored:Mei", "Updated:Mei", "Saved:Mei"]
    seen.clear()
    async with db.session() as s:
        (await s.scalars(sa.select(Note))).one().text = "changed"
    assert seen[-1] == "Deleted:changed"
    assert "Updated:changed" not in seen
