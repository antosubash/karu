"""Factories and seeders with SQLAlchemy models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from karu import orm
from karu._internal.json import SecretStr
from karu.app import App, Options
from karu.config.models import DatabaseConfig
from karu.db import DB, UniqueViolationError, open_db
from karu.factory import Factory
from karu.schema import Blueprint, Schema
from karu.seed import seeder


class Base(orm.Model, DeclarativeBase):
    pass


class Owner(orm.Timestamps, Base):
    __tablename__ = "made_owners"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    pets: Mapped[list[Pet]] = relationship(init=False, back_populates="owner")


class Pet(orm.Uuid7Key, Base):
    __tablename__ = "made_pets"

    name: Mapped[str]
    tag: Mapped[str | None] = mapped_column(default=None)
    owner_id: Mapped[int | None] = mapped_column(sa.ForeignKey("made_owners.id"), default=None)
    owner: Mapped[Owner | None] = relationship(init=False, back_populates="pets")


class Shelf(Base):
    """A key that isn't called ``id``."""

    __tablename__ = "made_shelves"

    code: Mapped[str] = mapped_column(primary_key=True)


owners = Factory.for_model(Owner, lambda f: {"name": f.name()}).with_seed(7)
pets = Factory.for_model(Pet, lambda f: {"name": f.first_name()}).with_seed(11)


def _owners(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.timestamps_tz()


def _pets(t: Blueprint) -> None:
    t.uuid("id").primary()
    t.string("name")
    t.string("tag").nullable()
    t.big_integer("owner_id").nullable()


def _shelves(t: Blueprint) -> None:
    t.string("code").primary()


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("made_owners", _owners)
        await Schema(db).create("made_pets", _pets)
        await Schema(db).create("made_shelves", _shelves)
        yield db
    finally:
        await db.close()


def test_make_builds_models_without_a_database() -> None:
    made = pets.sequence({"tag": "a"}, {"tag": "b"}).count(3).make_many()
    assert [pet.tag for pet in made] == ["a", "b", "a"]
    assert [pet.name for pet in made] == [pet.name for pet in pets.count(3).make_many()]
    assert len({pet.id for pet in made}) == 3
    moment = datetime(2026, 1, 2, tzinfo=UTC)
    # The model's __init__ doesn't take these two.
    owner = owners.make(id=5, created_at=moment)
    assert (owner.id, owner.created_at) == (5, moment)
    assert pets.for_parent(owner).make().owner_id == 5
    with pytest.raises(TypeError, match="nme"):
        owners.make(nme="x")


async def test_create_saves_models_with_parents_and_children(handle: DB) -> None:
    owner = await owners.has(pets, count=2).create(db=handle, name="Ann")
    assert (owner.id, owner.name) == (1, "Ann")
    assert owner.created_at is not None
    pet = await pets.for_parent(owners).create(handle)
    assert pet.owner_id == 2
    assert (await pets.for_parent(owner, relation="owner").create(handle)).owner_id == 1
    shelf = await Factory.for_model(Shelf, lambda _f: {"code": "S1"}).create(handle)
    assert pets.for_parent(shelf, foreign_key="tag").make().tag == "S1"
    async with handle.session(read_only=True) as s:
        counts = sa.select(Pet.owner_id, sa.func.count()).group_by(Pet.owner_id)
        assert dict((await s.execute(counts)).all()) == {1: 3, 2: 1}


async def test_create_many_saves_all_or_none(handle: DB) -> None:
    shelves = Factory.for_model(Shelf, lambda _f: {}).sequence(lambda n: {"code": f"S{n % 3}"})
    made = await shelves.count(3).create_many(handle)
    assert [shelf.code for shelf in made] == [
        "S0",
        "S1",
        "S2",
    ]
    await handle.table("made_shelves").delete()
    with pytest.raises(UniqueViolationError):
        await shelves.count(4).create_many(handle)
    assert await handle.table("made_shelves").count() == 0
    with pytest.raises(UniqueViolationError):  # so are the rows that belong to them
        await owners.has(pets.state(id=UUID(int=1)), count=2).create(handle)
    assert await handle.table("made_owners").count() == 0


@pytest.mark.parametrize("mute", [False, True])
async def test_seeders_can_mute_model_events(handle: DB, mute: bool) -> None:
    seen: list[str] = []

    async def seed(db: DB) -> None:
        await owners.count(2).create_many(db)

    def listen(event: orm.Created) -> None:
        seen.append(event.model.name)

    options: dict[str, Any] = {"listeners": ((orm.Created, listen),)}
    app = App(Options(db=handle, seeders=(seeder("owners", seed),), **options))
    assert await app.seeder(mute_events=mute).run() == ["owners"]
    assert len(seen) == (0 if mute else 2)
    assert await handle.table("made_owners").count() == 2
