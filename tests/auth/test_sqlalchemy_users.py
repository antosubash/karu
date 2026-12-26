"""``ModelUsers`` with SQLAlchemy models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    WriteOnlyMapped,
    load_only,
    mapped_column,
    relationship,
)

from karu import orm
from karu._internal.json import SecretStr
from karu.auth import ModelUsers
from karu.config import DatabaseConfig
from karu.db import DB, open_db
from karu.schema import Blueprint, Schema
from karu.testing.contracts import contract_users_provider

BEFORE = datetime(2020, 1, 1, tzinfo=UTC)


class Base(orm.Model, DeclarativeBase):
    pass


class _Login:
    id: Any
    email: Any
    pw_hash: Any
    rem_tok: Any
    email_verified_at: Any

    def auth_id(self) -> int | str:
        return self.id if isinstance(self.id, int) else str(self.id)

    def auth_password(self) -> str:
        return self.pw_hash

    def remember_token(self) -> str | None:
        return self.rem_tok

    def set_remember_token(self, token: str | None) -> None:
        self.rem_tok = token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = datetime.now(UTC)


class Member(_Login, orm.SoftDeletes, orm.Timestamps, Base):
    __tablename__ = "sa_members"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "member"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    email: Mapped[str] = mapped_column("mail_addr")
    pw_hash: Mapped[str] = mapped_column("password", info=orm.HIDDEN)
    rem_tok: Mapped[str | None] = mapped_column(
        "remember_token", info=orm.HIDDEN, default=None, deferred=True
    )
    name: Mapped[str] = mapped_column(default="")
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)


class Editor(Member):
    __mapper_args__ = {"polymorphic_identity": "editor"}  # noqa: RUF012

    level: Mapped[int | None] = mapped_column(default=None)
    notes: Mapped[str | None] = mapped_column(default=None, deferred=True)


class Owner(Member):
    __tablename__ = "sa_owners"
    __mapper_args__ = {"polymorphic_identity": "owner"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(sa.ForeignKey("sa_members.id"), primary_key=True, init=False)
    share: Mapped[int]


class Guest(_Login, Base):
    __tablename__ = "sa_guests"

    id: Mapped[UUID] = mapped_column(sa.Uuid, primary_key=True, default_factory=uuid4)
    email: Mapped[str]
    pw_hash: Mapped[str]
    rem_tok: Mapped[str | None] = mapped_column(default=None)


class Club(Base):
    __tablename__ = "sa_clubs"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Visit(Base):
    __tablename__ = "sa_visits"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    player_id: Mapped[int] = mapped_column(sa.ForeignKey("sa_players.id"))


class Player(_Login, Base):
    """Loads its club as the case says, and has a list that no query loads."""

    __tablename__ = "sa_players"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    pw_hash: Mapped[str]
    club_id: Mapped[int] = mapped_column(sa.ForeignKey("sa_clubs.id"))
    rem_tok: Mapped[str | None] = mapped_column(default=None)
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)
    club: Mapped[Club] = relationship(lazy="subquery", init=False)
    visits: WriteOnlyMapped[Visit] = relationship(init=False)


class Keeper(_Login, Base):
    __tablename__ = "sa_keepers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    pw_hash: Mapped[str]
    club_id: Mapped[int] = mapped_column(sa.ForeignKey("sa_clubs.id"))
    rem_tok: Mapped[str | None] = mapped_column(default=None)
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)
    club: Mapped[Club] = relationship(lazy="joined", init=False)


class Coach(_Login, Base):
    """Is queried with the tables of its subclasses, by an outer join."""

    __tablename__ = "sa_coaches"
    __mapper_args__ = {  # noqa: RUF012
        "polymorphic_on": "kind",
        "polymorphic_identity": "coach",
        "with_polymorphic": "*",
    }

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    email: Mapped[str]
    pw_hash: Mapped[str]
    rem_tok: Mapped[str | None] = mapped_column(default=None)
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)


class HeadCoach(Coach):
    __tablename__ = "sa_head_coaches"
    __mapper_args__ = {"polymorphic_identity": "head"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(sa.ForeignKey("sa_coaches.id"), primary_key=True, init=False)


def _coaches(t: Blueprint) -> None:
    t.id()
    t.string("kind")
    t.string("email")
    t.string("pw_hash")
    t.string("rem_tok").nullable()
    t.timestamp_tz("email_verified_at").nullable()


def _head_coaches(t: Blueprint) -> None:
    t.big_integer("id").primary()


def _clubs(t: Blueprint) -> None:
    t.id()
    t.string("name")


def _players(t: Blueprint) -> None:
    t.id()
    t.string("email")
    t.string("pw_hash")
    t.foreign_id("club_id")
    t.string("rem_tok").nullable()
    t.timestamp_tz("email_verified_at").nullable()


def _visits(t: Blueprint) -> None:
    t.id()
    t.foreign_id("player_id")


def _members(t: Blueprint) -> None:
    t.id()
    t.string("kind")
    t.string("mail_addr")
    t.string("password")
    t.string("remember_token").nullable()
    t.string("name")
    t.integer("level").nullable()
    t.string("notes").nullable()
    t.timestamp_tz("email_verified_at").nullable()
    t.timestamps_tz()
    t.timestamp_tz("deleted_at").nullable()


def _owners(t: Blueprint) -> None:
    t.big_integer("id").primary()
    t.integer("share")


def _guests(t: Blueprint) -> None:
    t.uuid("id").primary()
    t.string("email")
    t.string("pw_hash")
    t.string("rem_tok").nullable()


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest) -> str:
    if request.param == "sqlite":
        return "sqlite+aiosqlite:///:memory:"
    return request.getfixturevalue("pg_schema_url")


@pytest.fixture
async def handle(db_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await Schema(db).create("sa_members", _members)
        await Schema(db).create("sa_owners", _owners)
        await Schema(db).create("sa_guests", _guests)
        yield db
    finally:
        await db.close()


async def _add[M](db: DB, record: M) -> M:
    async with db.session() as session:
        session.add(record)
    return record


async def _stored(users: ModelUsers[Any], user: Any) -> Any:
    return await users.find_by_id(user.id)


def _member_users(db: DB, model_cls: type[Any] = Member) -> ModelUsers[Any]:
    # A column's name or a field's name.
    return ModelUsers(model_cls, email_col="mail_addr", password_col="pw_hash", db=db)


@pytest.mark.parametrize("model_cls", [Member, Editor])
async def test_users_contract(handle: DB, model_cls: type[Member]) -> None:
    ada = await _add(handle, model_cls(email="ada@x.test", pw_hash="$first"))
    users = _member_users(handle)

    async def change_email(user: Any, email: str) -> None:
        async with handle.session() as session:
            (await session.get_one(Member, user.id)).email = email

    await contract_users_provider(
        users, existing_user=ada, existing_email="ada@x.test", change_email=change_email
    )
    assert type(await users.find_by_id(ada.id)) is model_cls


async def test_users_contract_with_uuid_keys(handle: DB) -> None:
    bob = await _add(handle, Guest(email="bob@x.test", pw_hash="$first"))
    users = ModelUsers(Guest, password_col="pw_hash", remember_token_col="rem_tok", db=handle)
    await contract_users_provider(
        users, existing_user=bob, existing_email="bob@x.test", missing_id=str(uuid4())
    )
    for other in ("1", 1):  # a login of a user with another kind of key
        assert await users.find_by_id(other) is None


async def test_a_provider_refuses_users_of_other_classes(handle: DB) -> None:
    ada = await _add(handle, Member(email="ada@x.test", pw_hash="$first"))
    editors = _member_users(handle, Editor)
    assert await editors.find_by_id(ada.id) is None
    assert await editors.find_by_email("ada@x.test") is None
    for change in (editors.update_password(ada, "x"), editors.mark_email_as_verified(ada)):
        with pytest.raises(TypeError, match="stores Editor, not Member"):
            await change


async def test_users_of_subclasses_have_all_their_columns(handle: DB) -> None:
    await _add(handle, Member(email="ada@x.test", pw_hash="$1"))
    editor = await _add(handle, Editor(email="ed@x.test", pw_hash="$1", level=3, notes="x"))
    owner = await _add(handle, Owner(email="ow@x.test", pw_hash="$1", share=50))
    users = _member_users(handle)
    stored = await _stored(users, editor)
    assert (stored.level, stored.notes) == (3, "x")
    stored = await users.find_by_email("ow@x.test")
    assert isinstance(stored, Owner) and stored.share == 50
    assert await users.update_password(owner, "$2")
    assert (await _stored(users, owner)).auth_password() == "$2"
    assert await users.mark_email_as_verified(owner)
    assert (await _stored(users, owner)).has_verified_email()


async def test_deleted_users_are_not_found(handle: DB) -> None:
    ada = await _add(handle, Member(email="ada@x.test", pw_hash="$first"))
    async with handle.session() as session:
        session.add(ada)
        await session.delete(ada)
    users = _member_users(handle)
    assert await users.find_by_id(ada.id) is None
    assert await users.find_by_email("ada@x.test") is None


async def test_saving_a_user_later_does_not_bring_back_an_old_password(handle: DB) -> None:
    ada = await _add(handle, Member(email="ada@x.test", pw_hash="$first"))
    users = _member_users(handle)
    await users.update_password(ada, "$second")
    await users.update_remember_token(ada, "token")
    await users.mark_email_as_verified(ada)
    copy = await _stored(users, ada)
    assert copy.has_verified_email()
    await users.update_password(copy, "$third")
    async with handle.session() as session:
        session.add(ada)
        ada.name = "Ada"
    stored = await _stored(users, ada)
    assert (stored.name, stored.pw_hash) == ("Ada", "$third")


@pytest.mark.parametrize("model_cls", [Player, Keeper])
async def test_a_user_with_an_eager_relation_is_saved(
    handle: DB, model_cls: type[Player | Keeper]
) -> None:
    schema = Schema(handle)
    await schema.create("sa_clubs", _clubs)
    await schema.create("sa_players", _players)
    await schema.create("sa_keepers", _players)
    await schema.create("sa_visits", _visits)
    async with handle.session() as session:
        session.add(club := Club(name="Chess"))
        await session.flush()
        session.add(model_cls(email="a@b.c", pw_hash="old", club_id=club.id))
    users = ModelUsers(model_cls, db=handle)
    user = await users.find_by_id(1)
    assert user is not None

    assert await users.mark_email_as_verified(user)
    fresh = await users.find_by_id(1)
    assert fresh is not None
    assert fresh.has_verified_email()


@pytest.mark.parametrize("model_cls", [Coach, HeadCoach])
async def test_a_user_that_is_queried_with_its_subclasses_is_saved(
    handle: DB, model_cls: type[Coach]
) -> None:
    schema = Schema(handle)
    await schema.create("sa_coaches", _coaches)
    await schema.create("sa_head_coaches", _head_coaches)
    async with handle.session() as session:
        session.add(model_cls(email="a@b.c", pw_hash="x"))
    users = ModelUsers(model_cls, db=handle)
    user = await users.find_by_id(1)
    assert user is not None

    assert await users.mark_email_as_verified(user)
    fresh = await users.find_by_id(1)
    assert fresh is not None
    assert fresh.has_verified_email()


async def test_an_address_that_was_changed_meanwhile_is_not_verified(handle: DB) -> None:
    ada = await _add(handle, Member(email="ada@x.test", pw_hash="$first"))
    users = _member_users(handle)
    await handle.table("sa_members").update({"mail_addr": "new@x.test"})
    assert await users.mark_email_as_verified(ada) is False
    assert not ada.has_verified_email()
    stored = await _stored(users, ada)
    assert stored.email == "new@x.test" and not stored.has_verified_email()
    assert await users.mark_email_as_verified(stored) is True
    assert (await _stored(users, ada)).has_verified_email()


async def test_only_the_changed_column_is_written(handle: DB) -> None:
    ada = await _add(handle, Member(email="ada@x.test", pw_hash="$first"))
    await handle.table("sa_members").update({"updated_at": BEFORE})
    ada.name = "Not saved"
    users = _member_users(handle)
    await users.update_password(ada, "$second")
    await users.update_remember_token(ada, "token")
    stored = await _stored(users, ada)
    assert (stored.name, stored.updated_at) == ("", BEFORE)

    seen: list[Any] = []
    handle.on_query(lambda event: seen.append(event.sql))
    await users.mark_email_as_verified(ada)
    stored = await _stored(users, ada)
    assert stored.name == "" and stored.has_verified_email() and stored.updated_at > BEFORE
    assert any("UPDATE sa_members SET email_verified_at" in str(sql) for sql in seen)


async def test_users_with_columns_that_are_not_loaded(handle: DB) -> None:
    await _add(handle, Member(email="ada@x.test", pw_hash="$first"))
    async with handle.session(read_only=True) as session:
        query = sa.select(Member).options(load_only(Member.email))
        ada = (await session.scalars(query)).one()
    users = _member_users(handle)
    await users.update_password(ada, "$second")
    assert ada.auth_password() == "$second"
    await users.update_remember_token(ada, None)
    assert ada.remember_token() is None


async def test_a_column_that_does_not_exist(handle: DB) -> None:
    bob = await _add(handle, Guest(email="bob@x.test", pw_hash="$first"))
    with pytest.raises(ValueError, match="Guest has no column 'remember_token'"):
        await ModelUsers(Guest, password_col="pw_hash", db=handle).update_remember_token(bob, "x")


def test_a_provider_says_how_to_create_its_users() -> None:
    users = ModelUsers(Member, password_col="pw_hash", remember_token_col="rem_tok")
    assert users.model is Member
    assert (users.email_field, users.password_field) == ("email", "pw_hash")
    assert users.remember_token_field == "rem_tok"
    assert ModelUsers(Guest, password_col="pw_hash").remember_token_field is None


async def test_a_provider_creates_users_in_its_own_database(handle: DB) -> None:
    users = _member_users(handle)
    created = await users.create(email=" Ada@X.test ", pw_hash="$first", name="Ada")
    found = await users.find_by_email("ada@x.test")
    assert found is not None
    assert (found.id, found.email, found.name) == (created.id, "ada@x.test", "Ada")


def test_model_users_rejects_non_authenticatable_at_construction() -> None:
    from typing import cast

    class _PlainModel(Base):
        __tablename__ = "sa_plain_non_auth"

        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        email: Mapped[str] = mapped_column(default="")

    class _RememberColumnCollision(Base):
        __tablename__ = "sa_remember_col_collision"

        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        remember_token: Mapped[str | None] = mapped_column(default=None)

        def auth_id(self) -> int:
            return self.id

        def auth_password(self) -> str:
            return "hash"

        def set_remember_token(self, token: str | None) -> None:
            self.remember_token = token

    with pytest.raises(TypeError, match=r"_PlainModel must implement Authenticatable") as exc1:
        ModelUsers(cast(Any, _PlainModel))
    for method in ("auth_id", "auth_password", "remember_token", "set_remember_token"):
        assert method in str(exc1.value)

    with pytest.raises(
        TypeError, match=r"_RememberColumnCollision must implement Authenticatable"
    ) as exc2:
        ModelUsers(cast(Any, _RememberColumnCollision))
    assert "remember_token" in str(exc2.value)


async def test_find_by_ids_handles_empty_invalid_duplicates_and_soft_deletes(handle: DB) -> None:
    ada = await _add(handle, Member(email="ada@x.test", pw_hash="$1"))
    bob = await _add(handle, Member(email="bob@x.test", pw_hash="$1"))
    gone = await _add(handle, Member(email="gone@x.test", pw_hash="$1"))
    async with handle.session() as session:
        session.add(gone)
        await session.delete(gone)

    users = _member_users(handle)
    assert await users.find_by_ids([]) == []
    assert await users.find_by_ids(["not-an-int", "also-bad"]) == []

    loaded = await users.find_by_ids([ada.id, str(ada.id), bob.id, gone.id, "bad", 999999])
    assert len(loaded) == 2
    assert {u.id for u in loaded} == {ada.id, bob.id}


async def test_find_by_ids_with_uuid_keys(handle: DB) -> None:
    bob = await _add(handle, Guest(email="bob@x.test", pw_hash="$1"))
    eve = await _add(handle, Guest(email="eve@x.test", pw_hash="$1"))
    users = ModelUsers(Guest, password_col="pw_hash", remember_token_col="rem_tok", db=handle)

    loaded = await users.find_by_ids([str(bob.id), str(eve.id), str(bob.id), "1", 1, str(uuid4())])
    assert len(loaded) == 2
    assert {u.id for u in loaded} == {bob.id, eve.id}


async def test_find_by_ids_chunks_large_batches(handle: DB) -> None:
    total = 550
    async with handle.session() as session:
        created = [Member(email=f"chunk{i}@x.test", pw_hash="$1") for i in range(total)]
        session.add_all(created)
        await session.flush()
        ids = [m.id for m in created]

    users = _member_users(handle)
    selects = 0

    def _count(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        nonlocal selects
        if statement.lstrip().upper().startswith("SELECT"):
            selects += 1

    from sqlalchemy import event

    engine = handle.primary_engine.sync_engine
    event.listen(engine, "before_cursor_execute", _count)
    try:
        loaded = await users.find_by_ids(ids)
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert len(loaded) == total
    assert selects == 2
