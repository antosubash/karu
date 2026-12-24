"""``Unique`` and ``Exists`` with SQLAlchemy models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from enum import Enum
from typing import Any

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import orm
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.schema import Blueprint, Schema
from karu.validation import Exists, Unique, ValidationError, field, validate


class Role(Enum):
    ADMIN = "a"
    GUEST = "g"


class Base(orm.Model, DeclarativeBase):
    pass


class Member(orm.Uuid7Key, orm.SoftDeletes, Base):
    __tablename__ = "rule_members"

    email: Mapped[str] = mapped_column("email_address")
    role: Mapped[Role] = mapped_column(sa.Enum(Role, native_enum=False), default=Role.GUEST)


class Animal(Base):
    __tablename__ = "rule_animals"

    number: Mapped[int] = mapped_column("animal_number", primary_key=True, init=False)
    name: Mapped[str]


class Dog(Animal):
    __tablename__ = "rule_dogs"

    number: Mapped[int] = mapped_column(
        "dog_number", sa.ForeignKey("rule_animals.animal_number"), primary_key=True, init=False
    )
    breed: Mapped[str]


class Seat(Base):
    __tablename__ = "rule_seats"

    row: Mapped[int] = mapped_column(primary_key=True)
    place: Mapped[int] = mapped_column(primary_key=True)


def _members(t: Blueprint) -> None:
    t.uuid("id").primary()
    t.string("email_address")
    t.string("role")
    t.timestamp_tz("deleted_at").nullable()


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


def _animals(t: Blueprint) -> None:
    t.id("animal_number")
    t.string("name")


def _dogs(t: Blueprint) -> None:
    t.big_integer("dog_number").primary()
    t.string("breed")


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("rule_members", _members)
        await Schema(db).create("rule_animals", _animals)
        await Schema(db).create("rule_dogs", _dogs)
        yield db
    finally:
        await db.close()


class Form(BaseModel):
    email: str = ""
    role: Role = Role.GUEST
    name: str = ""
    breed: str = ""


async def _fails(db: DB, data: dict[str, Any], name: str, rule: Any) -> bool:
    try:
        await validate(Form, data, field(name, rule), db=db)
    except ValidationError as exc:
        assert list(exc.errors) == [name]
        return True
    return False


async def test_rules_read_the_field_from_the_models_column(handle: DB) -> None:
    async with handle.session() as s:
        s.add(ada := Member(email="ada@x.test", role=Role.ADMIN))
        s.add(gone := Member(email="gone@x.test"))
        await s.flush()
        await s.delete(gone)
    taken, free = {"email": "ada@x.test"}, {"email": "bo@x.test"}
    assert await _fails(handle, taken, "email", Unique(Member))
    assert not await _fails(handle, free, "email", Unique(Member))
    assert not await _fails(handle, taken, "email", Exists(Member))
    assert await _fails(handle, free, "email", Exists(Member))
    for own in (ada, ada.id, str(ada.id), ada.id.hex):
        assert not await _fails(handle, taken, "email", Unique(Member, ignore=own))
    assert await _fails(handle, taken, "email", Unique(Member, ignore=gone))

    # A unique index counts deleted rows, so the rule does too.
    deleted = {"email": "gone@x.test"}
    assert await _fails(handle, deleted, "email", Unique(Member))
    kept = Unique(Member, where={"deleted_at": None})
    assert not await _fails(handle, deleted, "email", kept)


async def test_rules_compare_enums_as_they_are_stored(handle: DB) -> None:
    async with handle.session() as s:
        s.add(Member(email="ada@x.test", role=Role.ADMIN))
    assert not await _fails(handle, {"role": "a"}, "role", Exists(Member))
    assert await _fails(handle, {"role": "g"}, "role", Exists(Member))
    data = {"email": "ada@x.test"}
    assert await _fails(handle, data, "email", Unique(Member, where={"role": Role.ADMIN}))
    assert not await _fails(handle, data, "email", Unique(Member, where={"role": Role.GUEST}))


async def test_rules_find_inherited_columns_in_the_parents_table(handle: DB) -> None:
    async with handle.session() as s:
        s.add(rex := Dog(name="Rex", breed="Boxer"))
    assert await _fails(handle, {"breed": "Boxer"}, "breed", Unique(Dog))
    assert await _fails(handle, {"name": "Rex"}, "name", Unique(Dog))
    assert not await _fails(handle, {"breed": "Boxer"}, "breed", Unique(Dog, ignore=rex))
    assert not await _fails(handle, {"name": "Rex"}, "name", Unique(Dog, ignore=rex))


async def test_other_classes_and_composite_keys_are_refused(handle: DB) -> None:
    with pytest.raises(TypeError, match="Expected table name or Karu model class"):
        await _fails(handle, {"email": "x"}, "email", Unique(Form))
    with pytest.raises(TypeError, match="primary key of one column"):
        await _fails(handle, {"email": "x"}, "email", Unique(Member, ignore=Seat(row=1, place=1)))
