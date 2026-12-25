"""A small app with users, which every test of the package builds for itself."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from karu import Options, db, orm
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import TestClient
from karu.testing.web import TestResponse
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_admin import AdminPackage

PASSWORD = "correct horse battery"


class Browser(TestClient):
    """A client that asks for pages, as a browser does."""

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        headers = {"accept": "text/html", **(kwargs.pop("headers", None) or {})}
        return await super().request(method, url, headers=headers, **kwargs)


class Base(orm.Model, DeclarativeBase):
    """The base class of the app's models."""


class User(orm.Timestamps, Base):
    """The app's own user, which knows nothing of the panel."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


def _define_users(t: Blueprint) -> None:
    t.id()
    t.string("name")
    t.string("email").unique()
    t.string("password")
    t.string("remember_token_hash").nullable()
    t.timestamps_tz()


async def _create_users(schema: Schema) -> None:
    await schema.create("users", _define_users)


def app_options(
    package: AdminPackage | None = None, *migrations: Migration, **settings: str
) -> Options:
    """The app with the panel turned on."""
    values = {"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false", **settings}
    return Options(
        env=read_testing_env(values),
        packages=(package or AdminPackage(),),
        users=ModelUsers(User, remember_token_col="remember_token_hash"),
        migrations=(Migration(name="m1_create_users", up=_create_users), *migrations),
    )


@asynccontextmanager
async def signed_in(options: Options) -> AsyncGenerator[Browser]:
    """The app with someone signed in, who can send forms without their token."""
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        client.acting_as(ada)
        with client.without_csrf():
            yield client
