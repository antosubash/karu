"""Records are named by their titles."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_admin import AdminPackage, Resource, anyone, titles
from karu_admin.resources import sections_of


class Base(orm.Model, DeclarativeBase):
    """The models of the clinic."""


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Visit(Base):
    __tablename__ = "visits"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.id"))
    note: Mapped[str] = mapped_column(default="")


async def _create(schema: Schema) -> None:
    def customers(t: Blueprint) -> None:
        t.id()
        t.string("name")

    def visits(t: Blueprint) -> None:
        t.id()
        t.foreign_id("customer_id")
        t.string("note")

    await schema.create("customers", customers)
    await schema.create("visits", visits)

    def codes(t: Blueprint) -> None:
        t.string("id").primary()
        t.string("name")

    def items(t: Blueprint) -> None:
        t.id()
        t.string("code_id")

    await schema.create("codes", codes)
    await schema.create("items", items)


_VISITS = Resource(Visit, can_create=anyone, can_edit=anyone, can_delete=anyone)


@asynccontextmanager
async def _panel(database: str, *resources: Resource[Any]) -> AsyncGenerator[Browser]:
    package = AdminPackage(resources=resources, can_enter=anyone, can_operate=anyone)
    clinic = Migration(name="m2_clinic", up=_create)
    options = app_options(package, clinic, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        ada = await users.create(name="Ada", email="ada@example.com", password="x")
        client.acting_as(ada)
        async with db.session() as session:
            session.add_all([Customer(name="Grace Hopper"), Customer(name="Alan Turing")])
        with client.without_csrf():
            yield client


async def test_references_are_named_listed_searched_and_chosen(database: str) -> None:
    async with _panel(database, Resource(Customer), _VISITS) as client:
        new = await client.get("/admin/data/visits/new")
        new.assert_see_text("New Visit").assert_see('<option value="2">Alan Turing</option>')
        sent = await client.post("/admin/data/visits/new", data={"customer_id": "1"})
        sent.assert_status(303)
        for url in ("/admin/data/visits", "/admin/data/visits/show/1"):
            (await client.get(url)).assert_see_text("Grace Hopper")
        (await client.get("/admin/data/visits?q=hopp")).assert_see_text("1 record")
        (await client.get("/admin/data/visits?q=turing")).assert_see_text("0 records")
        (await client.get("/admin/data/customers/show/1")).assert_see("<h1>Grace Hopper</h1>")
        history = await client.get("/admin/history")
        history.assert_see_text("Visits #1").assert_see_text("Customer")


async def test_a_hidden_section_keeps_its_names(database: str) -> None:
    hidden = Resource(Customer, can_view=lambda _: False)
    async with _panel(database, hidden, _VISITS) as client:
        await client.post("/admin/data/visits/new", data={"customer_id": "1"})
        for url in ("/admin/data/visits", "/admin/data/visits/show/1", "/admin/data/visits/new"):
            (await client.get(url)).assert_ok().assert_dont_see("Grace")
        (await client.get("/admin/data/visits?q=hopp")).assert_see_text("0 records")


async def test_a_long_list_is_not_offered(database: str, monkeypatch: Any) -> None:
    monkeypatch.setattr(titles, "MOST_CHOICES", 1)
    async with _panel(database, Resource(Customer), _VISITS) as client:
        page = await client.get("/admin/data/visits/new")
        page.assert_dont_see("<option").assert_see('type="number"')
        page.assert_see_text("Type the key that the list of Customers shows")


class Code(Base):
    """Has a key that an address writes differently."""

    __tablename__ = "codes"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]


class Item(Base):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    code_id: Mapped[str] = mapped_column(sa.ForeignKey("codes.id"))


async def test_a_key_with_a_slash_can_be_chosen(database: str) -> None:
    async with _panel(database, Resource(Code), Resource(Item, can_create=anyone)) as client:
        async with db.session() as session:
            session.add(Code(id="a/b", name="Slash"))
        (await client.get("/admin/data/items/new")).assert_see('value="a/b">Slash')
        sent = await client.post("/admin/data/items/new", data={"code_id": "a/b"})
        sent.assert_status(303)
        (await client.get("/admin/data/items?q=slas")).assert_see_text("1 record")


@pytest.mark.parametrize("title", [Customer.id, Visit.customer_id])
def test_a_title_has_to_be_text(title: Any) -> None:
    with pytest.raises(ValueError, match="title= needs a text column"):
        sections_of([Resource(title.class_, title=title)])


async def test_no_search_columns_means_no_search_through_references(database: str) -> None:
    visits = Resource(Visit, can_create=anyone, search=())
    async with _panel(database, Resource(Customer), visits) as client:
        await client.post("/admin/data/visits/new", data={"customer_id": "1"})
        (await client.get("/admin/data/visits?q=hopp")).assert_see_text("0 records")
        (await client.get("/admin/data/visits")).assert_dont_see('role="search"')
