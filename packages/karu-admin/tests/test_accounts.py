"""The accounts of those who can use the panel are guarded from the other people in it."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Browser, User, app_options
from karu import StartupError, db, orm
from karu.auth import Ability, ModelUsers
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from sqlalchemy import func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from karu_admin import AdminPackage, Resource, anyone
from karu_admin.access import add_member
from karu_admin.accounts import id_field
from karu_admin.models import AdminChange

_GUARDED = "only an operator can change it"


class Other(orm.Model, DeclarativeBase):
    """A second base, with its own view of the users' table."""


class Person(Other):
    __tablename__ = "users"

    number: Mapped[int] = mapped_column("id", primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    name: Mapped[str] = mapped_column(default="")


class Teams(orm.Model, DeclarativeBase):
    """A base whose deletions reach users through a relationship."""


class Teammate(Teams):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    team_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("teams.id", ondelete="SET NULL"), default=None
    )


class Team(Teams):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    people: Mapped[list[Teammate]] = relationship(cascade="all, delete-orphan", init=False)


class Nameless(orm.Model, DeclarativeBase):
    """A base whose model of the users leaves their key out."""


class Addresses(Nameless):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(primary_key=True)


async def _teams(schema: Schema) -> None:
    def team(t: Blueprint) -> None:
        t.id()

    def column(t: Blueprint) -> None:
        t.foreign_id("team_id").nullable()

    await schema.create("teams", team)
    await schema.alter("users", column)


_USERS = Resource(User, can_edit=anyone, can_delete=anyone)
_PEOPLE = Resource(Person, name="people", can_create=anyone)


@asynccontextmanager
async def _panel(
    database: str, *resources: Resource[Any], **settings: Any
) -> AsyncGenerator[Browser]:
    """A panel with two members, Ada and Mallory, and Bob who isn't one. Mallory is signed in."""
    package = AdminPackage(resources=resources or (_USERS,), **settings)
    teams = Migration(name="m2_teams", up=_teams)
    options = app_options(package, teams, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            people = [
                User(name=name, email=f"{name.lower()}@example.com", password="x")
                for name in ("Ada", "Mallory", "Bob")
            ]
            session.add_all(people)
        users = client.app.users
        assert users is not None
        for member in people[:2]:
            await add_member(users, member, member.email)
        client.acting_as(people[1])
        with client.without_csrf():
            yield client


async def _emails() -> dict[int, str]:
    async with db.session(read_only=True) as session:
        query = select(User.id, User.email).execution_options(with_trashed=True)
        return {key: email for key, email in await session.execute(query)}


async def test_a_member_cannot_take_over_another(database: str) -> None:
    async with _panel(database) as client:
        (await client.get("/admin/data/users/edit/1")).assert_status(403)
        sent = await client.post("/admin/data/users/edit/1", data={"email": "evil@example.com"})
        sent.assert_status(403)
        (await client.get("/admin/data/users/delete/1")).assert_status(403)
        (await client.post("/admin/data/users/delete/1")).assert_status(403)
        assert (await _emails())[1] == "ada@example.com"
        page = (await client.get("/admin/data/users/show/1")).assert_ok().assert_see_text(_GUARDED)
        page.assert_dont_see("users/delete/1").assert_dont_see("users/edit/1")


async def test_other_accounts_can_still_be_changed(database: str) -> None:
    async with _panel(database) as client:
        sent = await client.post("/admin/data/users/edit/3", data={"email": "rob@example.com"})
        sent.assert_status(303)
        (await client.post("/admin/data/users/delete/3")).assert_status(303)
        assert 3 not in await _emails()


async def test_an_operator_can_change_a_member(database: str) -> None:
    async with _panel(database, can_operate=anyone) as client:
        sent = await client.post("/admin/data/users/edit/1", data={"email": "new@example.com"})
        sent.assert_status(303)
        (await client.post("/admin/data/users/delete/1")).assert_status(303)


async def test_your_own_account_can_be_changed_with_a_warning(database: str) -> None:
    async with _panel(database) as client:
        page = await client.get("/admin/data/users/edit/2")
        page.assert_ok().assert_see_text("You were let into the admin panel")
        (await client.get("/admin/data/users/edit/3")).assert_dont_see("let into the admin panel")
        sent = await client.post("/admin/data/users/edit/2", data={"name": "Mal"})
        sent.assert_status(303)


async def test_an_operator_is_warned_about_a_members_address(database: str) -> None:
    async with _panel(database, can_operate=anyone) as client:
        page = await client.get("/admin/data/users/edit/1")
        page.assert_see_text("This person was let into the admin panel")


@pytest.mark.parametrize("own", [True, False], ids=["own", "other"])
async def test_nobody_but_an_operator_makes_an_operator(database: str, own: bool) -> None:
    def operates(user: User) -> bool:
        return user.name == "Boss"

    async with _panel(database, can_operate=operates) as client:
        record = 2 if own else 3
        sent = await client.post(f"/admin/data/users/edit/{record}", data={"name": "Boss"})
        sent.assert_status(422)
        async with db.session() as session:
            assert await session.scalar(select(func.count()).select_from(AdminChange)) == 0
            assert (await session.get_one(User, record)).name != "Boss"


@pytest.mark.parametrize(
    "rule", [lambda u: u.name == "Ada", Ability(lambda u: u.name == "Ada", user_type=User)]
)
async def test_an_app_with_its_own_rule_is_guarded_too(database: str, rule: Any) -> None:
    def may_enter(user: User) -> bool:
        return user.name in ("Ada", "Mallory", "Carol")

    async with _panel(database, _USERS, _PEOPLE, can_enter=may_enter) as client:
        (await client.get("/admin/data/users/edit/1")).assert_status(403)
        sent = await client.post("/admin/data/users/edit/3", data={"name": "Carol"})
        sent.assert_status(422).assert_see_text("give an account access")
        new = {"name": "Carol", "email": "carol@example.com"}
        (await client.post("/admin/data/people/new", data=new)).assert_status(422)
        assert len(await _emails()) == 3


async def test_a_membership_that_no_longer_counts_still_guards(database: str) -> None:
    async with _panel(database) as client:
        async with db.session() as session:
            (await session.get_one(User, 1)).email = "moved@example.com"
        (await client.get("/admin/data/users/edit/1")).assert_status(403)


async def test_a_second_model_of_the_users_is_guarded(database: str) -> None:
    people = Resource(Person, name="people", can_edit=anyone, can_delete=anyone)
    async with _panel(database, people) as client:
        sent = await client.post("/admin/data/people/edit/1", data={"email": "evil@example.com"})
        sent.assert_status(403)
        (await client.post("/admin/data/people/delete/1")).assert_status(403)


async def test_a_cascade_cannot_delete_a_member(database: str) -> None:
    teams = Resource(Team, can_delete=anyone)
    async with _panel(database, teams) as client:
        async with db.session() as session:
            session.add(Team())
            session.add(Team())
        async with db.session() as session:
            (await session.get_one(Teammate, 1)).team_id = 1
            (await session.get_one(Teammate, 3)).team_id = 2
        (await client.post("/admin/data/teams/delete/1")).assert_status(403)
        assert len(await _emails()) == 3
        (await client.post("/admin/data/teams/delete/2")).assert_status(303)
        assert len(await _emails()) == 2


async def test_a_rule_that_reads_the_database_does_not_see_the_promotion(database: str) -> None:
    async def operates(user: User) -> bool:
        async with db.session(read_only=True) as session:
            return await session.scalar(select(User.name).where(User.id == user.id)) == "Boss"

    async with _panel(database, can_operate=operates) as client:
        sent = await client.post("/admin/data/users/edit/2", data={"name": "Boss"})
        sent.assert_status(422)
        (await client.post("/admin/data/users/edit/1", data={"name": "x"})).assert_status(403)


@pytest.mark.parametrize(("schema", "field"), [("main", "id"), ("public", "id"), ("crm", None)])
def test_only_the_default_schema_holds_the_users(schema: str, field: str | None) -> None:
    class Schemas(orm.Model, DeclarativeBase):
        """A base that names the schema of a table called users."""

    class Qualified(Schemas):
        __tablename__ = "users"
        __table_args__ = {"schema": schema}  # noqa: RUF012

        id: Mapped[int] = mapped_column(primary_key=True, init=False)

    assert id_field(Qualified, User) == field


async def test_a_model_of_the_users_needs_their_key() -> None:
    addresses = Resource(Addresses, can_edit=anyone)
    options = app_options(AdminPackage(resources=(addresses,)))
    with pytest.raises(StartupError, match="doesn't map their key"):
        async with Browser(options):
            pass


class Soft(orm.Model, DeclarativeBase):
    """A base whose users are only marked as deleted."""


class Kept(orm.SoftDeletes, Soft):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    name: Mapped[str] = mapped_column(default="")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


async def _deletable(schema: Schema) -> None:
    def column(t: Blueprint) -> None:
        t.soft_deletes_tz()

    await schema.alter("users", column)


async def test_a_member_who_is_only_marked_as_deleted_is_guarded(database: str) -> None:
    package = AdminPackage(resources=(Resource(Kept, name="users", can_delete=anyone),))
    deletable = Migration(name="m2_deletable", up=_deletable)
    options = replace(
        app_options(package, deletable, DB_URL=database),
        users=ModelUsers(Kept, remember_token_col="remember_token_hash"),
    )
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            people = [Kept(email=f"{n}@example.com") for n in ("ada", "mallory", "bob")]
            session.add_all(people)
        users = client.app.users
        assert users is not None
        for member in people[:2]:
            await add_member(users, member, member.email)
        client.acting_as(people[1])
        with client.without_csrf():
            (await client.post("/admin/data/users/delete/1")).assert_status(403)
            (await client.post("/admin/data/users/delete/3")).assert_status(303)
            (await client.post("/admin/data/users/restore/3")).assert_status(303)
            async with db.session() as session:  # as an operator or the app would delete Ada
                await session.delete(await session.get_one(Kept, 1))
            (await client.post("/admin/data/users/restore/1")).assert_status(403)
