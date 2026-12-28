"""An app for several companies, whose rows the panel shows to those who may see them all."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any

import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    column_property,
    mapped_column,
    object_session,
    relationship,
)

from karu_admin import AdminPackage, Resource, anyone

_company: ContextVar[int | None] = ContextVar("company", default=None)


@contextmanager
def in_company(key: int) -> Generator[None]:
    token = _company.set(key)
    try:
        yield
    finally:
        _company.reset(token)


class Base(orm.Model, DeclarativeBase):
    """The models of an app for several companies."""


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class CompanyOwned(orm.TenantOwned, kw_only=True, eq=False, repr=False):
    __tenant_column__ = "company_id"
    company_id: Mapped[int] = mapped_column(sa.ForeignKey("companies.id"), init=False)

    @classmethod
    def current_tenant(cls) -> int:
        if (company := _company.get()) is None:
            raise orm.TenantError("No company was chosen.")
        return company


class Region(Base):
    """A shared row, whose customers belong to several companies."""

    __tablename__ = "regions"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    customers: Mapped[list[Customer]] = relationship(cascade="all", lazy="selectin", init=False)


class Customer(CompanyOwned, Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    region_id: Mapped[int | None] = mapped_column(sa.ForeignKey("regions.id"), default=None)


class Invoice(CompanyOwned, Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    number: Mapped[str]
    customer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("customers.id"), default=None)
    code: Mapped[str | None] = mapped_column(default=None)
    lines: Mapped[list[Line]] = relationship(cascade="all, delete-orphan", init=False)


class Line(CompanyOwned, Base):
    __tablename__ = "lines"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    invoice_id: Mapped[int] = mapped_column(sa.ForeignKey("invoices.id"))


class Document(CompanyOwned, Base):
    __tablename__ = "documents"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "document"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    name: Mapped[str]


class Contract(Document):
    """A child with a table of its own, which has no column for the company."""

    __tablename__ = "contracts"
    __mapper_args__ = {"polymorphic_identity": "contract"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(sa.ForeignKey("documents.id"), primary_key=True, init=False)
    amount: Mapped[int] = mapped_column(default=0)


class Team(CompanyOwned, Base):
    """Adds a row of its own company once it is saved."""

    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]

    def after_create(self) -> None:
        session = object_session(self)
        assert session is not None
        session.add(draft := Draft(name=f"Plan of {self.name}"))
        draft.company_id = self.company_id


class Member(CompanyOwned, Base):
    """A user account that belongs to a company."""

    __tablename__ = "members"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    is_staff: Mapped[bool]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        """Nobody stays signed in."""


class Office(orm.TenantOwned, Base):
    """Is a tenant itself: its own key is the one that counts."""

    __tablename__ = "offices"
    __tenant_column__ = "id"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]

    @classmethod
    def current_tenant(cls) -> int:
        raise orm.TenantError("No office was chosen.")


class Desk(orm.TenantOwned, Base):
    """Belongs to an office, and refers to a customer of a company."""

    __tablename__ = "desks"
    __tenant_column__ = "office_id"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    office_id: Mapped[int] = mapped_column(sa.ForeignKey("offices.id"))
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.id"))

    @classmethod
    def current_tenant(cls) -> int:
        return Office.current_tenant()


class Preferences(CompanyOwned, Base):
    """Has one row for each company, with the company's key as its own."""

    __tablename__ = "preferences"

    company_id: Mapped[int] = mapped_column(
        sa.ForeignKey("companies.id"), primary_key=True, init=False
    )
    color: Mapped[str]


class Draft(CompanyOwned, orm.SoftDeletes, Base):
    __tablename__ = "drafts"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Visit(Base):
    """A shared row that refers to one of a company."""

    __tablename__ = "visits"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.id"))


class Counted(Base):
    """Has no tenant, but counts the rows of all of them."""

    __tablename__ = "counted"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    invoices: Mapped[int] = column_property(sa.select(sa.func.count(Invoice.id)).scalar_subquery())


class PlainBase(DeclarativeBase):
    """The base class of a model that isn't an ``orm.Model``."""


class Bare(PlainBase):
    """Maps the table of a tenant's model without its mixin."""

    __table__ = Customer.__table__


class Wide(CompanyOwned, Base):
    """Has the tenant's column behind many others."""

    __tablename__ = "wide"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    a: Mapped[str]
    b: Mapped[str]
    c: Mapped[str]
    d: Mapped[str]
    e: Mapped[str]
    company_id: Mapped[int] = mapped_column(init=False, sort_order=1)


async def create_tables(schema: Schema) -> None:
    def companies(t: Blueprint) -> None:
        t.id()
        t.string("name")

    def customers(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.string("name")
        t.foreign_id("region_id").nullable().constrained("regions")

    def invoices(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.string("number")
        t.foreign_id("customer_id").nullable().constrained("customers")
        t.string("code").nullable().unique()
        t.unique(["company_id", "number"])

    def lines(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.foreign_id("invoice_id").constrained("invoices")

    def documents(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.string("kind")
        t.string("name")

    def contracts(t: Blueprint) -> None:
        t.foreign_id("id").primary().constrained("documents", on_delete="cascade")
        t.integer("amount")

    def drafts(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.string("name")
        t.soft_deletes_tz()

    def visits(t: Blueprint) -> None:
        t.id()
        t.foreign_id("customer_id").constrained("customers", on_delete="cascade")

    def members(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.string("email")
        t.boolean("is_staff")
        t.string("password")

    def desks(t: Blueprint) -> None:
        t.id()
        t.foreign_id("office_id").constrained("offices")
        t.foreign_id("customer_id").constrained("customers")

    def teams(t: Blueprint) -> None:
        t.id()
        t.foreign_id("company_id").constrained("companies")
        t.string("name")

    def counted(t: Blueprint) -> None:
        t.id()

    await schema.create("companies", companies)
    await schema.create("regions", companies)
    await schema.create("customers", customers)
    await schema.create("invoices", invoices)
    await schema.create("lines", lines)
    await schema.create("documents", documents)
    await schema.create("contracts", contracts)
    await schema.create("drafts", drafts)
    await schema.create("visits", visits)
    await schema.create("members", members)
    await schema.create("offices", companies)
    await schema.create("desks", desks)
    await schema.create("teams", teams)
    await schema.create("counted", counted)


def open_to_all(model: type[Any], **options: Any) -> Resource[Any]:
    allowed: dict[str, Any] = dict.fromkeys(
        ("can_view", "can_create", "can_edit", "can_delete"), anyone
    )
    return Resource(model, **{**allowed, **options})


COMPANIES = Resource(Company)
CUSTOMERS = open_to_all(Customer)
INVOICES = open_to_all(Invoice)


@asynccontextmanager
async def panel(database: str, *resources: Resource[Any]) -> AsyncGenerator[Browser]:
    """The panel with Acme (1) and Bolt (2), which each have a customer with the same key."""
    package = AdminPackage(resources=resources, can_enter=anyone, can_operate=anyone)
    options = app_options(
        package, Migration(name="m2_companies", up=create_tables), DB_URL=database
    )
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="ada@example.com", password="x"))
        for name in ("Acme", "Bolt"):
            async with db.session() as session:
                session.add(company := Company(name=name))
                await session.flush()
            with in_company(company.id):
                async with db.session() as session:
                    session.add(customer := Customer(name=f"{name}'s customer"))
                    await session.flush()
                    session.add(Invoice(number=f"{name}-1", customer_id=customer.id))
        with client.without_csrf():
            yield client


async def rows_of(model: type[Any]) -> list[Any]:
    with orm.all_tenants():
        async with db.session() as session:
            query = sa.select(model).order_by(model.id).execution_options(with_trashed=True)
            return list(await session.scalars(query))


def offered(html: str, name: str) -> list[str]:
    """Return what a list in the form offers."""
    found = re.search(rf'<select id="field-{name}".*?</select>', html, re.DOTALL)
    return re.findall(r'<option value="[^"]+"[^>]*>([^<]+)</option>', found[0]) if found else []
