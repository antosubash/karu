"""Hidden and encrypted columns of ``karu.orm`` models stay out of JSON, logs and queues."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pydantic
import pytest
import sqlalchemy as sa
from pydantic import BaseModel, RootModel, TypeAdapter, field_serializer
from sqlalchemy.ext.associationproxy import AssociationProxy, association_proxy
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    attribute_keyed_dict,
    composite,
    mapped_column,
    relationship,
    selectinload,
)

from karu import App, Options, orm
from karu._internal.json import SecretStr, decode_json, encode_json_str
from karu._internal.payload import from_payload, to_payload
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.crypt import Encrypted
from karu.crypt.encrypter import generate_key
from karu.db import DB, DBError, open_db
from karu.log.scrubber import scrub_value
from karu.openapi.schema import is_schema_candidate
from karu.schema import Blueprint, Schema


class Base(orm.Model, DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "hidden_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    api_key: Mapped[str] = mapped_column(info=orm.HIDDEN, default="team-secret")
    members: Mapped[list[Member]] = relationship(init=False, back_populates="team")
    owners: Mapped[list[Member]] = relationship(viewonly=True, init=False, info=orm.HIDDEN)


class Member(Base):
    __tablename__ = "hidden_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int | None] = mapped_column(sa.ForeignKey("hidden_teams.id"), default=None)
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="member-secret")
    token: Mapped[str | None] = mapped_column(orm.EncryptedText, default="token-secret")
    pin: Mapped[pydantic.SecretStr | None] = mapped_column(
        orm.EncryptedText(pydantic.SecretStr), default=None
    )
    team: Mapped[Team | None] = relationship(default=None, back_populates="members")


class Admin(Member):
    """Single-table inheritance: the hidden columns are inherited."""


@dataclass
class Wrapper:
    member: Member


class Page(BaseModel):
    member: Member
    members: list[Member] = []
    anything: Any = None


def _member() -> Member:
    return Member(id=1, team=Team(id=2))


@pytest.mark.parametrize("kind", [Member, Admin])
def test_hidden_fields_are_left_out(kind: type[Member]) -> None:
    member = kind(id=1, team=Team(id=2))
    page = Page(
        member=member,
        members=[member],
        anything={"in": [member, Wrapper(member), Page(member=member)]},
    )
    dumps = [
        encode_json_str(member),
        encode_json_str(page),
        page.model_dump_json(),
        str(page.model_dump()),
        str(to_payload(page, computed=True)),
        str(TypeAdapter(kind).dump_python(member)),
        repr(member),
        str(scrub_value(member)),
        str(scrub_value({"found": [member]})),
    ]
    for dump in dumps:
        assert "secret" not in dump
        assert "'id': 1" in dump or '"id":1' in dump or "id=1" in dump


def test_json_has_loaded_values_and_stops_at_cycles() -> None:
    member = _member()
    assert member.team is not None
    assert encode_json_str(member) == '{"id":1,"team_id":null,"team":{"id":2}}'
    assert encode_json_str(member.team) == '{"id":2,"members":[{"id":1,"team_id":null}]}'


class Card:
    def __init__(self, number: str, name: str) -> None:
        self.number, self.name = number, name

    def __composite_values__(self) -> tuple[str, str]:
        return self.number, self.name


class Person(Base):
    __tablename__ = "hidden_people"

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(sa.ForeignKey("hidden_people.id"), default=None)
    status: Mapped[str] = mapped_column(default="draft")
    notes: Mapped[str | None] = mapped_column(default=None, deferred=True)
    scratch: list[str] = dataclasses.field(default_factory=list)
    card: Mapped[Card | None] = composite(
        mapped_column("number", orm.EncryptedText, nullable=True),
        mapped_column("holder", sa.String(50), nullable=True),
        default=None,
    )
    lead: Mapped[Person | None] = relationship(
        default=None, back_populates="team", remote_side=[id]
    )
    team: Mapped[dict[int, Person]] = relationship(
        init=False, back_populates="lead", collection_class=attribute_keyed_dict("id")
    )
    names: AssociationProxy[list[str]] = association_proxy("team", "status", init=False)

    def __karu_json__(self) -> dict[str, Any]:
        return {**super().__karu_json__(), "url": f"/people/{self.id}"}


def test_json_has_only_columns_and_relations_and_can_be_extended() -> None:
    lead = Person(id=1, card=Card("card-secret", "Ann"))
    Person(id=2, lead=lead)
    assert decode_json(encode_json_str(lead)) == {
        "id": 1,
        "lead_id": None,
        "status": "draft",
        "holder": "Ann",
        "team": {
            "2": {"id": 2, "lead_id": None, "status": "draft", "holder": None, "url": "/people/2"}
        },
        "url": "/people/1",
    }
    assert TypeAdapter(Person).json_schema() == {"title": "Person"}


def test_many_to_many_models_and_hidden_composites() -> None:
    class Own(orm.Model, DeclarativeBase):
        pass

    links = sa.Table(
        "links",
        Own.metadata,
        sa.Column("post", sa.ForeignKey("posts.id")),
        sa.Column("tag", sa.ForeignKey("tags.id")),
    )

    class Post(Own):
        __tablename__ = "posts"
        id: Mapped[int] = mapped_column(primary_key=True)
        tags: Mapped[list[Tag]] = relationship(
            secondary=links, back_populates="posts", default_factory=list
        )
        card: Mapped[Card | None] = composite(
            mapped_column("number", sa.String, nullable=True),
            mapped_column("holder", sa.String, nullable=True),
            default=None,
            info=orm.HIDDEN,
        )

    class Tag(Own):
        __tablename__ = "tags"
        id: Mapped[int] = mapped_column(primary_key=True)
        posts: Mapped[list[Post]] = relationship(secondary=links, back_populates="tags", init=False)

    tags = [Tag(id=n) for n in range(20)]
    posts = [Post(id=n, tags=list(tags), card=Card("card-secret", "x")) for n in range(20)]
    # Following every path between them would never end.
    assert decode_json(encode_json_str(posts[0])) == {
        "id": 0,
        "tags": [{"id": n} for n in range(20)],
    }


def test_a_model_that_an_override_writes_keeps_its_relations() -> None:
    class Own(orm.Model, DeclarativeBase):
        pass

    class User(Own):
        __tablename__ = "users"
        id: Mapped[int] = mapped_column(primary_key=True)
        comments: Mapped[list[Comment]] = relationship(init=False, back_populates="author")

    class Post(Own):
        __tablename__ = "posts"
        id: Mapped[int] = mapped_column(primary_key=True)
        author_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id"), init=False)
        author: Mapped[User] = relationship()

    class Comment(Own):
        __tablename__ = "comments"
        id: Mapped[int] = mapped_column(primary_key=True)
        author_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id"), init=False)
        post_id: Mapped[int | None] = mapped_column(sa.ForeignKey("posts.id"), init=False)
        author: Mapped[User] = relationship(back_populates="comments")
        post: Mapped[Post] = relationship()

        def __karu_json__(self) -> dict[str, Any]:
            return {"post": self.post.__karu_json__()}

    writer = User(id=1)
    Comment(id=1, author=writer, post=Post(id=5, author=User(id=2)))
    shown = decode_json(encode_json_str(writer))["comments"][0]["post"]
    assert shown["author"]["id"] == 2


def test_a_column_that_is_added_later_can_be_hidden() -> None:
    class Own(orm.Model, DeclarativeBase):
        pass

    class Late(Own):
        __tablename__ = "late"
        id: Mapped[int] = mapped_column(primary_key=True)

    late: Any = Late
    late.token = mapped_column("token", orm.EncryptedText)
    item: Any = Late(id=1)
    item.token = "late-secret"
    assert "secret" not in encode_json_str(item) + repr(item)


def test_queues_refuse_models() -> None:
    class ById(BaseModel):
        member: Member

        @field_serializer("member")
        def _id(self, member: Member) -> int:
            return member.id

    class Whole(BaseModel):
        member: Member

        @field_serializer("member", mode="wrap")
        def _member(self, member: Member, dump: Any) -> Any:
            return dump(member)

    class Stored(BaseModel):
        member: Member

        def to_payload(self) -> dict[str, Any]:
            return self.model_dump(mode="json")

    assert to_payload(ById(member=_member())) == {"member": 1}
    for job in (
        Whole(member=_member()),
        Stored(member=_member()),
        Page(member=_member()),
        Wrapper(_member()),
        RootModel[list[Member]]([_member()]),
        {"member": _member()},
        _member(),
    ):
        with pytest.raises(TypeError, match="pass its id"):
            to_payload(job)
    assert from_payload(Wrapper, {"member": {"id": 1}}).member == {"id": 1}


def test_a_request_cannot_fill_a_model() -> None:
    with pytest.raises(pydantic.ValidationError, match="instance of Member"):
        Page.model_validate({"member": {"id": 3, "password": "given"}})


def test_the_api_document_describes_the_visible_columns() -> None:
    assert is_schema_candidate(Member)
    described = TypeAdapter(list[Member]).json_schema(mode="serialization")
    assert described["items"] == {
        "title": "Member",
        "type": "object",
        "properties": {
            "id": {"title": "Id", "type": "integer"},
            "team_id": {"anyOf": [{"type": "integer"}, {"type": "null"}], "title": "Team Id"},
        },
        "required": ["id", "team_id"],
    }


def test_encrypted_columns_refuse_comparisons() -> None:
    with pytest.raises(TypeError, match="can't be compared"):
        sa.select(Member).where(Member.token == "x")
    sa.select(Member).where(Member.token.is_(None))


@pytest.fixture
async def app(db_url: str) -> AsyncIterator[App]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))

    def members(t: Blueprint) -> None:
        t.id()
        t.big_integer("team_id").nullable()
        t.string("password")
        t.text("token").nullable()
        t.text("pin").nullable()

    def teams(t: Blueprint) -> None:
        t.id()
        t.string("api_key")

    try:
        await Schema(db).create("hidden_teams", teams)
        await Schema(db).create("hidden_members", members)
        yield App(Options(env=read_testing_env({"APP_KEY": generate_key()}), db=db))
    finally:
        await db.close()


def _db(app: App) -> DB:
    assert app.db is not None
    return app.db


async def test_encrypted_columns_read_what_the_app_encrypter_wrote(app: App) -> None:
    async with app.scope():
        # The form that 0.1.0 stored.
        assert app.encrypter is not None
        old = app.encrypter.encrypt_string("from-old", domain="crypt")
        await _db(app).table("hidden_members").insert({"id": 1, "password": "p", "token": old})
        async with _db(app).session() as s:
            wrapped: Any = Encrypted(SecretStr("from-new"))
            s.add(Member(id=50, token=wrapped, pin=pydantic.SecretStr("1234")))
        stored = await _db(app).table("hidden_members").where("id", 50).first()
        assert stored is not None
        assert stored["token"].startswith("v1.")
        assert "1234" not in stored["pin"]
        async with _db(app).session(read_only=True) as s:
            assert (await s.get_one(Member, 1)).token == "from-old"
            member = await s.get_one(Member, 50)
            assert member.token == "from-new"
            assert member.pin == pydantic.SecretStr("1234")


async def test_relations_that_are_not_loaded_are_left_out(app: App) -> None:
    async with app.scope():
        async with _db(app).session() as s:
            s.add(Member(id=1, team=Team(id=2)))
        saved = Team(id=3)
        async with _db(app).session() as s:
            s.add(saved)
        assert encode_json_str(saved) == '{"id":3}'
        async with _db(app).session() as s:
            found = await s.get_one(Team, 3)
            s.expunge(found)
            Member(id=9, team=found)  # not saved, and found.members isn't loaded
            assert encode_json_str(found) == '{"id":3}'
        async with _db(app).session(read_only=True) as s:
            member = (await s.scalars(sa.select(Member))).one()
            assert encode_json_str(member) == '{"id":1,"team_id":2}'
            both = selectinload(Team.members).selectinload(Member.team)
            team = await s.get_one(Team, 2, options=[both])
        assert encode_json_str(team) == '{"id":2,"members":[{"id":1,"team_id":2}]}'


async def test_errors_do_not_show_the_values(app: App) -> None:
    db = _db(app)
    with pytest.raises(DBError, match="APP_KEY") as no_key:
        async with db.session() as s:
            s.add(Member(id=1))
    async with app.scope():
        async with db.session() as s:
            s.add(Member(id=1))
        with pytest.raises(DBError) as duplicate:
            async with db.session() as s:
                s.add(Member(id=1))
        wrong: Any = 12345
        with pytest.raises(DBError, match="hold strings") as bad:
            async with db.session() as s:
                s.add(Member(id=2, token=wrong))
    for error in (no_key, duplicate, bad):
        assert "member-secret" not in str(error.value)
        assert "token-secret" not in str(error.value)
        assert "12345" not in str(error.value)


def test_a_broadcast_of_a_model_shows_only_what_a_response_would() -> None:
    sent = to_payload(Member(id=1, password="p", token="t"), computed=True)

    assert sent == {"id": 1, "team_id": None}


def test_the_hidden_fields_of_a_model_can_be_listed() -> None:
    assert orm.hidden_fields(Team) == {"api_key", "owners"}
