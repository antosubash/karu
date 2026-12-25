"""How the form asks, and where it says what is wrong."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, validates

from karu_admin import AdminPackage, Resource, anyone


class Base(orm.Model, DeclarativeBase):
    """The base class of the models."""


class Offer(Base):
    __tablename__ = "offers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    body: Mapped[str]
    code: Mapped[str] = mapped_column(sa.String(20))
    notes: Mapped[str] = mapped_column(sa.Text)
    price: Mapped[int]
    minutes: Mapped[int]

    @validates("price", "minutes")
    def _positive(self, key: str, value: int) -> int:
        if value <= 0:
            raise ValueError(f"{key} must be more than zero")
        return value


async def _create(schema: Schema) -> None:
    def offers(t: Blueprint) -> None:
        t.id()
        t.string("name")
        t.text("body")
        t.string("code", 20)
        t.text("notes")
        t.integer("price")
        t.integer("minutes")

    await schema.create("offers", offers)


@asynccontextmanager
async def _panel(database: str) -> AsyncGenerator[Browser]:
    offers = Resource(Offer, can_create=anyone, can_edit=anyone)
    package = AdminPackage(resources=(offers,), can_enter=anyone)
    migration = Migration(name="m2_offers", up=_create)
    options = app_options(package, migration, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="ada@example.com", password="x"))
        with client.without_csrf():
            yield client


_WRONG = {"name": "Cut", "body": "a", "code": "c", "notes": "n", "price": "0", "minutes": "-1"}


async def test_a_refused_value_says_so_at_its_field(database: str) -> None:
    async with _panel(database) as client:
        page = await client.post("/admin/data/offers/new", data=_WRONG)
        page.assert_status(422).assert_see_text("price must be more than zero")
        page.assert_see('id="field-price-problem"').assert_dont_see_text("minutes must be")
        async with db.session() as session:
            session.add(Offer(name="a", body="b", code="c", notes="n", price=1, minutes=1))
        page = await client.post("/admin/data/offers/edit/1", data=_WRONG)
        page.assert_status(422).assert_see_text("price must be more than zero")
        page.assert_see('id="field-price-problem"').assert_dont_see_text("minutes must be")


async def test_a_short_text_is_asked_in_one_line(database: str) -> None:
    async with _panel(database) as client:
        page = await client.get("/admin/data/offers/new")
        for name in ("name", "code"):
            page.assert_see(f'id="field-{name}" name="{name}" required type="text"')
        for name in ("body", "notes"):
            page.assert_see(f'<textarea id="field-{name}"')


async def test_a_line_break_that_an_input_would_drop_stays(database: str) -> None:
    async with _panel(database) as client:
        async with db.session() as session:
            session.add(Offer(name="a\rb", body="b", code="c", notes="n", price=1, minutes=1))
        page = await client.get("/admin/data/offers/edit/1")
        page.assert_see('<textarea id="field-name"')


class Span(Base):
    __tablename__ = "spans"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    code: Mapped[str] = mapped_column(sa.String(20))
    name: Mapped[str] = mapped_column(sa.String(40))
    start: Mapped[int]
    end: Mapped[int]
    quantity: Mapped[int]

    @validates("code")
    def _upper(self, key: str, value: str) -> str:
        return value.upper()

    @validates("name")
    def _prefixed(self, key: str, value: str) -> str:
        if not value.startswith(self.code):
            raise ValueError("name must start with the code")
        return value

    @validates("start")
    def _before(self, key: str, value: int) -> int:
        if self.end is not None and value > self.end:
            raise ValueError("start is after end")
        return value

    @validates("quantity")
    def _some(self, key: str, value: int) -> int:
        if value <= 0:
            raise ValueError("quantity must be more than zero")
        return value


async def test_only_what_the_constructor_would_refuse_is_shown(database: str) -> None:
    async def up(schema: Schema) -> None:
        def spans(t: Blueprint) -> None:
            t.id()
            t.string("code", 20)
            t.string("name", 40)
            t.integer("start")
            t.integer("end")
            t.integer("quantity")

        await schema.create("spans", spans)

    package = AdminPackage(resources=(Resource(Span, can_create=anyone),), can_enter=anyone)
    migration = Migration(name="m3_spans", up=up)
    options = app_options(package, migration, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="a@example.com", password="x"))
        values = {"code": "ab", "name": "AB-1", "start": "5", "end": "1", "quantity": "0"}
        with client.without_csrf():
            page = await client.post("/admin/data/spans/new", data=values)
        page.assert_status(422).assert_see_text("quantity must be more than zero")
        page.assert_see('id="field-quantity-problem"')
        page.assert_dont_see("start is after end")
        page.assert_dont_see("name must start with the code")
