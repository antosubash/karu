"""A small app with users and roles, which every test of the package builds for itself."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from karu import Options, Package, db, orm
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import TestClient
from karu.testing.web import TestResponse
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_teams import Role, TeamsPackage
from karu_teams.accounts import account_of


class Permission(StrEnum):
    """What people can do in the app, as most apps would write it."""

    REFUND = "orders:refund"
    OPERATE = "app:operate"
    EDIT_PAGES = "pages:edit"


STAFF = Role("staff", Permission.OPERATE, Permission.REFUND, label="Staff")
EDITOR = Role("editor", Permission.EDIT_PAGES)
OWNER = Role("owner", "*", "app:close")
ROLES = (STAFF, EDITOR, OWNER)


class Browser(TestClient):
    """A client that asks for pages, as a browser does."""

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        headers = {"accept": "text/html", **(kwargs.pop("headers", None) or {})}
        return await super().request(method, url, headers=headers, **kwargs)


class Base(orm.Model, DeclarativeBase):
    """The base class of the app's models."""


class Person:
    """What Karu asks of everyone who can sign in."""

    id: Any
    password: Any
    remember_token_hash: Any

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


class User(Person, orm.Timestamps, Base):
    """The app's own user, which knows nothing of roles."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    is_verified: Mapped[bool] = mapped_column(default=True)
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.is_verified

    def mark_email_as_verified(self) -> None:
        self.is_verified = True


def _define_users(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.string("email").unique()
    t.string("password")
    t.boolean("is_verified").default(True)
    t.string("remember_token_hash").nullable()
    t.timestamps_tz()


async def _create_users(schema: Schema) -> None:
    await schema.create("users", _define_users)


def app_options(
    package: TeamsPackage | None = None, *others: Package, users: Any = None, **settings: str
) -> Options:
    """The app with its roles."""
    values = {"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false", **settings}
    return Options(
        env=read_testing_env(values),
        packages=(package or TeamsPackage(roles=ROLES), *others),
        users=users or ModelUsers(User, remember_token_col="remember_token_hash"),
        migrations=(Migration(name="m1_create_users", up=_create_users),),
    )


async def add_user(email: str = "ada@example.com", *, is_verified: bool = True) -> User:
    """Save a user, and return them."""
    async with db.session() as session:
        session.add(user := User(name="Ada", email=email, is_verified=is_verified))
    return user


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


async def about(user: User, **more: str) -> dict[str, str]:
    """Return what a form about this account sends, as the page puts it there."""
    account = await account_of(user)
    assert account is not None
    return {"user": account.user_id, "since": account.created_at or "", **more}
