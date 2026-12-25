"""Small test app fixture used across karu-pages tests."""

from __future__ import annotations

from typing import Any

from karu import Options, orm
from karu.auth import ModelUsers
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import LiveServer, TestClient
from karu.testing.web import TestResponse
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_pages import PagesPackage

PASSWORD = "correct horse battery"


class Browser(TestClient):
    """A test client sending browser-like Accept headers."""

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        incoming = dict(kwargs.pop("headers", None) or {})
        if not any(k.lower() == "accept" for k in incoming):
            incoming["accept"] = "text/html"
        return await super().request(method, url, headers=incoming, **kwargs)


class Base(orm.Model, DeclarativeBase):
    """Base class for the test app's models."""


class User(orm.Timestamps, Base):
    """Minimal user model for testing authentication and authorization."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    is_editor: Mapped[bool] = mapped_column(default=False)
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
    t.boolean("is_editor").default(False)
    t.string("remember_token_hash").nullable()
    t.timestamps_tz()


async def _create_users(schema: Schema) -> None:
    await schema.create("users", _define_users)


def app_options(
    package: PagesPackage | None = None,
    *migrations: Migration,
    views_path: str | None = None,
    **settings: str,
) -> Options:
    """Build Options for an isolated test app with karu-pages enabled."""
    values = {"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false", **settings}
    return Options(
        env=read_testing_env(values),
        packages=(package or PagesPackage(),),
        users=ModelUsers(User, remember_token_col="remember_token_hash"),
        migrations=(Migration(name="m1_create_users", up=_create_users), *migrations),
        views_path=views_path,
    )


async def create_user(
    client: TestClient | LiveServer,
    *,
    name: str = "Ada",
    email: str = "ada@example.com",
    password: str = PASSWORD,
    is_editor: bool = True,
) -> User:
    """Insert a hashed test user directly into the database."""
    hashed = await client.app.hasher.make(password)
    account = User(name=name, email=email, password=hashed, is_editor=is_editor)
    async with client.app.db.session() as session:
        session.add(account)
        await session.flush()
    return account


async def sign_in(
    client: Browser,
    *,
    email: str = "ada@example.com",
    password: str = PASSWORD,
    editor_path: str = "/builder",
) -> str:
    """Sign into the page builder and return the active CSRF token."""
    login_page = await client.get(f"{editor_path}/login")
    login_page.assert_ok()
    token = _extract_hidden_token(login_page.text)
    resp = await client.post(
        f"{editor_path}/login",
        data={"_token": token, "email": email, "password": password},
    )
    resp.assert_redirect(editor_path)
    return token


def _extract_hidden_token(html: str) -> str:
    marker = 'name="_token" value="'
    start = html.index(marker) + len(marker)
    end = html.index('"', start)
    return html[start:end]


def extract_meta_csrf(html: str) -> str:
    """Read the CSRF token from ``<meta name="csrf-token" content="...">``."""
    marker = '<meta name="csrf-token" content="'
    start = html.index(marker) + len(marker)
    end = html.index('"', start)
    return html[start:end]
