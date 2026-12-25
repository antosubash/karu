"""An app whose users are kept in another way than usual."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from admin_app import PASSWORD, Browser, app_options
from karu.auth import ModelUsers
from karu.config import DatabaseConfig
from karu.crypt import SecretStr
from karu.db import DB, open_db
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_admin.access import members


class Base(DeclarativeBase):
    """Plain SQLAlchemy, without Karu's model."""


class Employee(Base):
    """Verifies addresses, has no remember token, and is stored in a database of its own."""

    __tablename__ = "employees"

    number: Mapped[int] = mapped_column(primary_key=True)
    mail: Mapped[str] = mapped_column("mail_address", unique=True)
    secret: Mapped[str]
    team: Mapped[str]
    floor: Mapped[int] = mapped_column(default=1)
    verified_at: Mapped[datetime | None]

    def auth_id(self) -> int:
        return self.number

    def auth_password(self) -> str:
        return self.secret

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        raise AssertionError(f"There is nowhere to keep {token}")

    def auth_email(self) -> str:
        return self.mail

    def has_verified_email(self) -> bool:
        return self.verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.verified_at = datetime.now(UTC)


@pytest.fixture
async def staff(tmp_path: Path) -> AsyncGenerator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'staff.db'}")))
    try:
        await db.exec(
            "CREATE TABLE employees (number INTEGER PRIMARY KEY, mail_address VARCHAR UNIQUE, "
            "secret VARCHAR, team VARCHAR, floor INTEGER, verified_at DATETIME)"
        )
        yield db
    finally:
        await db.close()


@pytest.fixture
async def client(staff: DB) -> AsyncGenerator[Browser]:
    users = ModelUsers(Employee, email_col="mail_address", password_col="secret", db=staff)
    options = replace(app_options(), users=users)
    async with Browser(options) as browser, browser.refresh_database():
        yield browser


async def test_an_account_that_the_command_cannot_make_is_left_to_the_app(client: Browser) -> None:
    done = await client.command().run("admin:grant", "ada@example.com")
    assert done.exit_code == 1
    assert "Create the Employee in the app first" in " ".join(done.output.split())


async def test_users_of_another_database_can_be_let_in(client: Browser) -> None:
    ada = await _employee(client, verified=True)
    (await client.command().run("admin:grant", "ada@example.com")).assert_success()
    client.acting_as(ada)
    (await client.get("/admin")).assert_ok()


async def test_an_address_that_nobody_proved_needs_a_second_yes(client: Browser) -> None:
    await _employee(client)
    done = await client.command().answer("n").run("admin:grant", "ada@example.com")
    assert done.exit_code == 1
    assert "never proved" in " ".join(done.output.split())
    assert await members() == []
    (await client.command().answer("y").run("admin:grant", "ada@example.com")).assert_success()
    assert len(await members()) == 1


async def test_staying_signed_in_is_not_offered_when_it_cannot_work(client: Browser) -> None:
    await _employee(client, verified=True)
    (await client.command().run("admin:grant", "ada@example.com")).assert_success()
    page = await client.get("/admin/login")
    page.assert_dont_see('name="remember"')
    token = page.text.split('name="_token" value="')[1].split('"')[0]
    form = {"_token": token, "email": "ada@example.com", "password": PASSWORD, "remember": "1"}
    (await client.post("/admin/login", data=form)).assert_redirect("/admin")


async def _employee(client: Browser, *, verified: bool = False) -> Employee:
    users = client.app.users
    assert isinstance(users, ModelUsers)
    secret = await client.app.hasher.make(PASSWORD)
    ada = await users.create(mail="ada@example.com", secret=secret, team="Sales")
    if verified:
        await users.mark_email_as_verified(ada)
    return ada


async def test_grant_handles_custom_type_without_python_type() -> None:
    import sqlalchemy as sa
    from karu import orm

    class OpaqueCode(sa.TypeDecorator[str]):
        impl = sa.String
        cache_ok = True

        @property
        def python_type(self) -> type[str]:
            raise NotImplementedError

    class CustomBase(orm.Model, DeclarativeBase):
        pass

    class BadgedUser(CustomBase):
        __tablename__ = "badged_users"

        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        email: Mapped[str]
        password: Mapped[str]
        badge: Mapped[str] = mapped_column(OpaqueCode())

        def auth_id(self) -> int:
            return self.id

        def auth_password(self) -> str:
            return self.password

        def remember_token(self) -> str | None:
            return None

        def set_remember_token(self, token: str | None) -> None:
            del token

    options = replace(app_options(), users=ModelUsers(BadgedUser))
    async with Browser(options) as browser, browser.refresh_database():
        await browser.app.db.exec(
            "CREATE TABLE badged_users (id INTEGER PRIMARY KEY, email VARCHAR UNIQUE, "
            "password VARCHAR, badge VARCHAR)"
        )
        done = await browser.command().run("admin:grant", "ada@example.com")
        assert done.exit_code == 1
        output = " ".join(done.output.split())
        assert "also needs badge" in output
        assert "Create the account in the app first" in output
