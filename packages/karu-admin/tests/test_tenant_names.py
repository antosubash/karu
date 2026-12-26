"""Tenants named in records, for a model of tenants that the panel doesn't list."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from admin_app import Browser, app_options
from karu import StartupError, db, orm
from karu.migrate import Migration
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.web import Request, Response
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from tenant_app import (
    INVOICES,
    Base,
    Company,
    CompanyOwned,
    Invoice,
    create_tables,
    in_company,
    offered,
    open_to_all,
)

from karu_admin import AdminPackage, AdminPages, Resource, anyone, page


def _nobody(*_: Any) -> bool:
    return False


async def _index(_request: Request) -> Response:
    return await page("admin::page")


def _routes(router: Router) -> None:
    router.get("/", _index).name("index")


def _pages(name: str = "companies", **options: Any) -> AdminPages:
    return AdminPages(name=name, label="Companies", routes=_routes, **options)


@asynccontextmanager
async def _panel(
    database: str, *resources: Resource[Any], **options: Any
) -> AsyncGenerator[Browser]:
    pages = _pages(tenant_names={CompanyOwned: Company.name}, **options)
    package = AdminPackage(
        resources=resources, can_enter=anyone, can_operate=anyone, pages=(pages,)
    )
    migration = Migration(name="m2_companies", up=create_tables)
    app = app_options(package, migration, DB_URL=database)
    async with Browser(app) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="ada@example.com", password="x"))
        for name in ("Acme", "Bolt"):
            async with db.session() as session:
                session.add(company := Company(name=name))
                await session.flush()
            with in_company(company.id):
                async with db.session() as session:
                    session.add(Invoice(number=f"{name}-1"))
        with client.without_csrf():
            yield client


async def test_a_tenant_is_named_and_chosen_without_a_resource_of_its_own(database: str) -> None:
    async with _panel(database, INVOICES) as client:
        listed = (await client.get("/admin/data/invoices?sort=number")).assert_ok()
        listed.assert_see_text_in_order(["Acme-1", "Acme", "Bolt-1", "Bolt"])
        listed.assert_see_text("Company").assert_dont_see("/admin/data/companies")
        form = (await client.get("/admin/data/invoices/new")).assert_ok()
        assert offered(form.text, "company_id") == ["Acme", "Bolt"]


async def test_a_resource_for_the_tenant_decides_who_sees_the_names(database: str) -> None:
    companies = Resource(Company, can_view=_nobody)
    async with _panel(database, INVOICES, companies) as client:
        listed = (await client.get("/admin/data/invoices")).assert_ok()
        listed.assert_dont_see_text("Acme ").assert_dont_see("/admin/data/companies")


async def test_only_those_who_may_use_the_pages_see_the_names(database: str) -> None:
    async with _panel(database, INVOICES, can_view=_nobody) as client:
        form = (await client.get("/admin/data/invoices/new")).assert_ok()
        assert offered(form.text, "company_id") == []


class DeskOwned(orm.TenantOwned, kw_only=True, eq=False, repr=False):
    __tenant_column__ = "office_id"
    office_id: Mapped[int] = mapped_column(init=False)

    @classmethod
    def current_tenant(cls) -> int:
        raise orm.TenantError("No office was chosen.")


class Office(CompanyOwned, Base):
    __tablename__ = "offices_of_companies"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Ticket(DeskOwned, Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    subject: Mapped[str]


async def _create_desks(schema: Schema) -> None:
    await create_tables(schema)

    def offices(t: Blueprint) -> None:
        t.id()
        t.string("name")
        t.integer("company_id")

    def tickets(t: Blueprint) -> None:
        t.id()
        t.string("subject")
        t.integer("office_id")

    await schema.create("offices_of_companies", offices)
    await schema.create("tickets", tickets)


class OtherBase(orm.Model, DeclarativeBase):
    pass


class Account(OtherBase):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    api_token: Mapped[str]
    note: Mapped[str] = mapped_column(info=orm.HIDDEN)


async def test_choices_for_the_tenant_win(database: str) -> None:
    only = open_to_all(Invoice, choices={Invoice.company_id: ((1, "Only one"),)})
    async with _panel(database, only) as client:
        form = (await client.get("/admin/data/invoices/new")).assert_ok()
        assert offered(form.text, "company_id") == ["Only one"]


async def test_a_tenant_that_has_a_tenant_itself_can_be_chosen(database: str) -> None:
    """Its rows are looked for in every tenant, as they are listed."""
    pages = _pages(tenant_names={DeskOwned: Office.name})
    package = AdminPackage(
        resources=(open_to_all(Ticket),), can_enter=anyone, can_operate=anyone, pages=(pages,)
    )
    migration = Migration(name="m2_desks", up=_create_desks)
    async with (
        Browser(app_options(package, migration, DB_URL=database)) as client,
        client.refresh_database(),
    ):
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="A", email="a@example.com", password="x"))
        async with db.session() as session:
            session.add(company := Company(name="Acme"))
            await session.flush()
        with in_company(company.id):
            async with db.session() as session:
                session.add(office := Office(name="Front"))
        with client.without_csrf():
            sent = {"office_id": str(office.id), "subject": "Chair"}
            (await client.post("/admin/data/tickets/new", data=sent)).assert_status(303)
            sent["office_id"] = "999"
            (await client.post("/admin/data/tickets/new", data=sent)).assert_status(422)


async def _start(database: str, *pages: AdminPages) -> None:
    package = AdminPackage(resources=(INVOICES,), can_enter=anyone, pages=pages)
    migration = Migration(name="m2_companies", up=create_tables)
    async with Browser(app_options(package, migration, DB_URL=database)):
        pass


@pytest.mark.parametrize(
    ("names", "problem"),
    [
        ({Company: Company.name}, "takes subclasses of orm.TenantOwned"),
        ({CompanyOwned: Company.id}, "needs a text column"),
        ({CompanyOwned: Account.api_token}, "sounds secret"),
        ({CompanyOwned: Account.note}, "is hidden or encrypted"),
        ({orm.TenantOwned: Company.name}, "takes subclasses of orm.TenantOwned"),
    ],
)
async def test_a_mistake_is_said_at_startup(
    database: str, names: dict[type[Any], Any], problem: str
) -> None:
    with pytest.raises(StartupError, match=problem):
        await _start(database, _pages(tenant_names=names))


async def test_a_kind_of_tenant_is_named_once(database: str) -> None:
    named = {CompanyOwned: Company.name}
    with pytest.raises(StartupError, match="a second time"):
        await _start(database, _pages("a", tenant_names=named), _pages("b", tenant_names=named))
