"""A login and a verification link count for one account, as it is stored now."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, orm
from karu.auth import (
    Authenticate,
    ModelUsers,
    require_user,
    signed_verification_url,
    verify_email_request,
)
from karu.config import Config
from karu.dates import now
from karu.db import DB
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.session import EncryptCookies, StartSession
from karu.testing import TestClient
from karu.web import Request, Response, json_response, no_content

JSON = {"Accept": "application/json"}


class Base(orm.Model, DeclarativeBase):
    pass


class Visitor(orm.Timestamps, Base):
    __tablename__ = "visitors"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="")  # as with a social login
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = now()


def _visitors(t: Blueprint) -> None:
    t.id()
    t.string("email").unique()
    t.string("password")
    t.string("remember_token_hash").nullable()
    t.timestamp_tz("email_verified_at").nullable()
    t.timestamps_tz()


async def _sign_up(db: DB, email: str) -> Visitor:
    async with db.session() as session:
        session.add(visitor := Visitor(email=email))
    return visitor


async def _log_in(request: Request) -> Response:
    guard = request.app.session_guard
    found = await request.app.users.find_by_email(request.path_params["email"])
    await guard.login(request, found, remember=True)
    return no_content()


async def _me(request: Request) -> Response:
    del request
    return json_response({"email": require_user(Visitor).email})


async def _verify(request: Request) -> Response:
    visitor = require_user(Visitor)
    # Another request changes the address after this one has loaded the user.
    await (
        request.app.db.table("visitors")
        .where("id", visitor.id)
        .update({"email": "new@example.com"})
    )
    await verify_email_request(request, visitor)
    return no_content()


def _web(router: Router, _cfg: Config) -> None:
    pages = router.middleware(EncryptCookies(), StartSession())
    pages.get("/login/{email}", _log_in)
    pages.middleware(Authenticate()).get("/me", _me)
    pages.middleware(Authenticate()).get("/verify/{id}/{hash}", _verify).name("verify")


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    users = ModelUsers(Visitor, remember_token_col="remember_token_hash")
    async with TestClient(Options(routes=Routes(web=_web), users=users)) as client:
        async with client.scope():
            await Schema(client.app.db).create("visitors", _visitors)
        yield client


async def _stored(app: App, visitor_id: int) -> Any:
    return await app.db.table("visitors").where("id", visitor_id).first()


async def test_a_login_without_a_password_ends_with_its_account(client: TestClient) -> None:
    db = client.app.db
    ada = await _sign_up(db, "ada@example.com")
    (await client.get("/login/ada@example.com", headers=JSON)).assert_status(204)
    (await client.get("/me", headers=JSON)).assert_json({"email": "ada@example.com"})

    async with db.session() as session:
        await session.delete(await session.get_one(Visitor, ada.id))
    bob = await _sign_up(db, "bob@example.com")
    # As SQLite does in a table that was made before Karu 0.0.8.
    await db.table("visitors").where("id", bob.id).update({"id": ada.id})
    (await client.get("/me", headers=JSON)).assert_status(401)


async def test_a_link_does_not_verify_an_address_that_replaces_its_own(client: TestClient) -> None:
    ada = await _sign_up(client.app.db, "ada@example.com")
    (await client.get("/login/ada@example.com", headers=JSON)).assert_status(204)
    url = signed_verification_url(client.app, ada, "verify")
    (await client.get(url, headers=JSON)).assert_status(403)
    row = await _stored(client.app, ada.id)
    assert (row["email"], row["email_verified_at"]) == ("new@example.com", None)
