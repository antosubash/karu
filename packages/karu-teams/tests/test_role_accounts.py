"""A role belongs to one account, whatever id or class someone else has."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast

import pytest
from karu import db, orm
from karu.auth import ApiToken, Authenticatable, ModelUsers, allows
from karu.dates import now
from sqlalchemy import delete, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from teams_app import STAFF, Base, Browser, Person, User, add_user, app_options

from karu_teams import can, grant_role, revoke_role, roles_of
from karu_teams.accounts import account_of, stored_account_of


class Customer(Person, Base):
    """Someone else who can sign in, from a table with ids of its own."""

    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)


class OldBase(orm.Model, DeclarativeBase):
    """A base of its own, because the table is mapped twice."""


class OldUser(Person, OldBase):
    """A user model that doesn't say when an account was made."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)


class Member(OldUser):
    """A kind of user in the same table."""


class Partner(OldUser):
    """A kind of user with a table, and so ids, of its own."""

    __tablename__ = "partners"
    __mapper_args__ = {"concrete": True}  # noqa: RUF012 - read by SQLAlchemy

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)


class BigPartner(Partner):
    """A kind of partner, in the table of the partners."""


class OtherUsers:
    """Users that don't come from ``ModelUsers``, such as those of another system."""

    def __init__(self) -> None:
        self._inner = ModelUsers(User, remember_token_col="remember_token_hash")

    async def find_by_id(self, user_id: int | str) -> User | None:
        return await self._inner.find_by_id(user_id)

    async def find_by_email(self, email: str) -> User | None:
        return await self._inner.find_by_email(email)

    async def update_remember_token(self, user: User, raw_token: str | None) -> None:
        await self._inner.update_remember_token(user, raw_token)

    async def update_password(
        self, user: User, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        return await self._inner.update_password(user, hashed_password, verified=verified)


async def _replace_account(client: Browser, user: User, email: str) -> User:
    """Delete an account, and give its id to a new one, as SQLite can."""
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == user.id))
    client.travel(60)
    taker = await add_user(email)
    async with db.session() as session:
        await session.execute(update(User).where(User.id == taker.id).values(id=user.id))
    async with db.session() as session:
        return await session.get_one(User, user.id)


@pytest.mark.parametrize("email", ["ada@example.com", "eve@example.com"])
async def test_the_id_of_a_deleted_account_gives_nothing(client: Browser, email: str) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    taker = await _replace_account(client, ada, email)
    assert taker.id == ada.id
    assert await roles_of(taker) == ()
    listed = await client.command().run("teams:roles")
    assert "no, it was given to an earlier account" in " ".join(listed.output.split())
    assert "ada@example.com" in listed.output  # whose role it was, and not whose id it is now

    await grant_role(taker, "staff")  # which takes over the row
    assert await roles_of(taker) == (STAFF,)
    assert await roles_of(ada) == ()


async def test_a_role_of_an_earlier_account_can_be_revoked(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    taker = await _replace_account(client, ada, "eve@example.com")
    assert await revoke_role(taker, "staff")
    assert await db.table("teams_roles").count() == 0


async def test_a_new_address_keeps_the_roles(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    async with db.session() as session:
        await session.execute(update(User).values(email="new@example.com"))
    async with db.session() as session:
        renamed = await session.scalar(select(User))
    assert await roles_of(renamed) == (STAFF,)


async def test_only_a_saved_account_gets_a_role(client: Browser) -> None:
    ada = await add_user()
    unsaved = User(name="Eve", email="eve@example.com")
    await _replace_account(client, ada, "zoe@example.com")
    for user in (unsaved, ada, None, object(), ApiToken("1", "ci", ("*",), user_id=ada.id)):
        with pytest.raises(ValueError, match="is not an account that"):
            await grant_role(user, "staff")


async def test_others_who_sign_in_have_no_roles_of_a_user_with_their_id(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    await db.table("teams_roles").update({"account_created_at": None})
    assert await roles_of(Customer(id=ada.id)) == ()
    assert await roles_of(ApiToken(str(ada.id), "ci", ("*",), user_id=ada.id)) == ()
    assert await roles_of(None) == ()


async def test_users_from_elsewhere_have_roles_too(database: str) -> None:
    options = app_options(users=OtherUsers(), DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        ada = await add_user()
        (await client.command().run("teams:grant", ada.email, "staff")).assert_success()
        assert await roles_of(ada) == (STAFF,)
        assert await roles_of(Customer(id=ada.id)) == ()
        assert await roles_of(object()) == ()
        assert ada.email in (await client.command().run("teams:roles")).output


async def test_without_created_at_the_id_alone_counts() -> None:
    """The limit that the README tells of."""
    users = ModelUsers(OldUser, remember_token_col="remember_token_hash")
    async with Browser(app_options(users=users)) as client, client.refresh_database():
        ada = await add_user()
        async with db.session() as session:
            old = await session.get_one(OldUser, ada.id)
        await grant_role(old, "staff")
        assert (await stored_account_of(old)).created_at is None
        assert await roles_of(old) == (STAFF,)


async def test_a_kind_of_user_with_ids_of_its_own_has_no_roles_of_a_user() -> None:
    users = ModelUsers(OldUser, remember_token_col="remember_token_hash")
    async with Browser(app_options(users=users)) as client, client.refresh_database():
        ada = await add_user()
        async with db.session() as session:
            await grant_role(await session.get_one(OldUser, ada.id), "staff")
        for kind, roles in ((Member, (STAFF,)), (Partner, ()), (BigPartner, ())):
            someone = kind(email="eve@example.com")
            someone.id = ada.id
            assert await roles_of(someone) == roles, kind


async def _without_created_at(user: User) -> User:
    async with db.session() as session:
        await session.execute(update(User).where(User.id == user.id).values(created_at=None))
    async with db.session() as session:
        return await session.get_one(User, user.id)


async def test_an_account_with_an_empty_created_at_has_no_roles(client: Browser) -> None:
    """Nothing tells it apart from an earlier account with its id."""
    ada = await _without_created_at(await add_user())
    for change in (grant_role(ada, "staff"), stored_account_of(ada)):
        with pytest.raises(ValueError, match="Fill created_at first"):
            await change
    refused = await client.command().run("teams:grant", ada.email, "staff")
    assert refused.exit_code == 1
    assert "Fill created_at first" in " ".join(refused.output.split())
    assert await db.table("teams_roles").count() == 0

    # As a user model without created_at stored it, before the app added one.
    row = {"user_id": str(ada.id), "role": "staff", "email": ada.email, "granted_at": now()}
    await db.table("teams_roles").insert({**row, "account_created_at": None})
    assert await roles_of(ada) == ()
    assert not await allows(can("orders:refund"), user=ada)
    listed = await client.command().run("teams:roles")
    assert "no, the account has nothing in created_at" in " ".join(listed.output.split())
    (await client.command().run("teams:revoke", ada.email, "staff")).assert_success()
    assert await db.table("teams_roles").count() == 0


async def test_a_created_at_that_is_no_time_counts_as_empty(client: Browser) -> None:
    ada = await add_user()
    await grant_role(ada, "staff")
    await db.table("teams_roles").update({"account_created_at": None})
    cast("Any", ada).created_at = "yesterday"
    assert await roles_of(ada) == ()


async def test_a_deleted_user_in_memory_keeps_roles_until_they_are_revoked(client: Browser) -> None:
    """The limit that the README tells of, and the way out of it."""
    ada = await add_user()
    await grant_role(ada, "staff")
    async with db.session() as session:
        await session.execute(delete(User).where(User.id == ada.id))
    assert await roles_of(ada) == (STAFF,)
    (await client.command().run("teams:revoke", ada.email, "staff")).assert_success()
    assert await roles_of(ada) == ()


async def test_the_same_moment_is_the_same_in_every_zone(client: Browser) -> None:
    ada = await add_user()
    account = await account_of(ada)
    moment = ada.created_at.astimezone(UTC)
    for same in (
        moment.astimezone(timezone(timedelta(hours=5, minutes=30))),
        moment.replace(tzinfo=None),
    ):
        copy = cast("Any", User(name="Ada", email=ada.email))
        copy.id, copy.created_at = ada.id, same
        assert isinstance(copy, Authenticatable)
        assert isinstance(copy.created_at, datetime)
        assert await account_of(copy) == account
