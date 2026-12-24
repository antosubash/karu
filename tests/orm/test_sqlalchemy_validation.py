"""``Unique`` and ``Exists`` with SQLAlchemy models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from enum import Enum
from typing import Annotated, Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import model, orm
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, open_db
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


class Staff(Base):
    __tablename__ = "rule_staff"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "staff"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    name: Mapped[str]
    token: Mapped[UUID] = mapped_column(sa.Uuid, default_factory=uuid4)
    code: Mapped[str | None] = mapped_column(orm.EncryptedText, default=None)


class Boss(Staff):
    __mapper_args__ = {"polymorphic_identity": "boss"}  # noqa: RUF012

    badge: Mapped[str | None] = mapped_column(use_existing_column=True, default=None)


class Guard(Staff):
    __mapper_args__ = {"polymorphic_identity": "guard"}  # noqa: RUF012

    badge: Mapped[str | None] = mapped_column(use_existing_column=True, default=None)


class Remote(Base):
    __tablename__ = "rule_remote"
    __table_args__ = {"schema": "other"}  # noqa: RUF012

    name: Mapped[str] = mapped_column(primary_key=True)


class Seat(Base):
    __tablename__ = "rule_seats"

    row: Mapped[int] = mapped_column(primary_key=True)
    place: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(default="")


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


def _staff(t: Blueprint) -> None:
    t.id()
    t.string("kind")
    t.string("name")
    t.uuid("token")
    t.text("code").nullable()
    t.string("badge").nullable()


def _seats(t: Blueprint) -> None:
    t.integer("row")
    t.integer("place")
    t.string("name")
    t.primary(["row", "place"])


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("rule_members", _members)
        await Schema(db).create("rule_animals", _animals)
        await Schema(db).create("rule_dogs", _dogs)
        await Schema(db).create("rule_staff", _staff)
        await Schema(db).create("rule_seats", _seats)
        yield db
    finally:
        await db.close()


class Form(BaseModel):
    email: str = ""
    role: Role = Role.GUEST
    name: str = ""
    breed: str = ""
    token: UUID = Field(default_factory=uuid4)
    number: str = ""


class Forms(BaseModel):
    members: list[Form]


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


async def test_rules_compare_an_enums_value_with_a_text_column(handle: DB) -> None:
    async with handle.session() as s:
        s.add(Member(email="a"))
    assert not await _fails(handle, {"role": "a"}, "role", Exists(Member, "email"))
    assert await _fails(handle, {"role": "g"}, "role", Exists(Member, "email"))


async def test_where_of_a_karu_model_takes_field_names(handle: DB) -> None:
    @model.dataclass(table="rule_seats")
    class OldSeat:
        row: Annotated[int, model.pk()]
        number: Annotated[int, model.Column(name="place")]
        name: str

    await handle.table("rule_seats").insert({"row": 1, "place": 7, "name": "A"})
    assert await _fails(handle, {"name": "A"}, "name", Unique(OldSeat, where={"number": 7}))
    assert not await _fails(handle, {"name": "A"}, "name", Unique(OldSeat, where={"number": 8}))


async def test_rules_find_inherited_columns_in_the_parents_table(handle: DB) -> None:
    async with handle.session() as s:
        s.add(rex := Dog(name="Rex", breed="Boxer"))
    assert await _fails(handle, {"breed": "Boxer"}, "breed", Unique(Dog))
    assert await _fails(handle, {"name": "Rex"}, "name", Unique(Dog))
    assert not await _fails(handle, {"breed": "Boxer"}, "breed", Unique(Dog, ignore=rex))
    assert not await _fails(handle, {"name": "Rex"}, "name", Unique(Dog, ignore=rex))


async def test_rules_of_subclasses(handle: DB) -> None:
    async with handle.session() as s:
        s.add_all([Animal(name="Tom"), Dog(name="Rex", breed="Boxer"), Staff(name="Ann")])
        s.add(bo := Boss(name="Bo", badge="b1"))
    boxer = Unique(Dog, where={"breed": "Boxer"})
    assert await _fails(handle, {"name": "Rex"}, "name", boxer)
    assert not await _fails(handle, {"name": "Tom"}, "name", boxer)
    # Exists wants a row of this class. Unique covers all rows of the table, as an index does.
    for kind, own, other in ((Dog, "Rex", "Tom"), (Boss, "Bo", "Ann")):
        assert not await _fails(handle, {"name": own}, "name", Exists(kind))
        assert await _fails(handle, {"name": other}, "name", Exists(kind))
        assert await _fails(handle, {"name": other}, "name", Unique(kind))
    assert await _fails(handle, {"name": "b1"}, "name", Unique(Guard, "badge"))
    assert await _fails(handle, {"name": "b1"}, "name", Exists(Guard, "badge"))
    assert not await _fails(handle, {"name": "Bo"}, "name", Unique("rule_staff", ignore=bo))
    assert not await _fails(handle, {"name": "Bo"}, "name", Unique(Boss, ignore=bo))


async def test_values_are_compared_as_the_column_stores_them(handle: DB) -> None:
    async with handle.session() as s:
        s.add(ann := Staff(name="Ann"))
    token = {"token": str(ann.token)}
    assert await _fails(handle, token, "token", Unique(Staff))
    assert not await _fails(handle, token, "token", Exists(Staff))
    for number, known in ((str(ann.id), True), ("x", False), ("9" * 30, False)):
        data = {"number": number}
        assert await _fails(handle, data, "number", Exists(Staff, "id")) is not known
        assert await _fails(handle, data, "number", Exists(Staff, "token"))
    with pytest.raises(TypeError, match="encrypted column can't be compared"):
        await _fails(handle, {"name": "x"}, "name", Unique(Staff, "code"))


async def test_rules_check_lists_in_batches(handle: DB) -> None:
    async with handle.session() as s:
        s.add(Member(email="1@x.test"))
    calls: list[str] = []
    handle.on_query(lambda event: calls.append(event.sql))
    data = {"members": [{"email": f"{n}@x.test"} for n in range(600)]}
    with pytest.raises(ValidationError) as caught:
        await validate(Forms, data, field("members.*.email", Unique(Member)), db=handle)
    assert list(caught.value.errors) == ["members.1.email"]
    assert len(calls) == 2


async def test_rules_use_the_models_schema(db_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    seen: list[str] = []
    db.on_query(lambda event: seen.append(event.sql))
    try:
        with pytest.raises(DBError):  # there is no such schema
            await _fails(db, {"name": "x"}, "name", Unique(Remote))
    finally:
        await db.close()
    assert "other.rule_remote" in seen[0]


async def test_other_classes_and_composite_keys(handle: DB) -> None:
    with pytest.raises(TypeError, match="Expected table name or Karu model class"):
        await _fails(handle, {"email": "x"}, "email", Unique(Form))
    async with handle.session() as s:
        s.add(seat := Seat(row=1, place=1, name="A"))
        s.add(Seat(row=1, place=2, name="B"))
    assert not await _fails(handle, {"name": "A"}, "name", Unique(Seat, ignore=seat))
    assert await _fails(handle, {"name": "B"}, "name", Unique(Seat, ignore=seat))
    with pytest.raises(TypeError, match="has several columns"):
        await _fails(handle, {"name": "A"}, "name", Unique(Seat, ignore=1))
    with pytest.raises(TypeError, match="has several columns"):
        await _fails(handle, {"name": "A"}, "name", Unique("rule_seats", ignore=seat))
