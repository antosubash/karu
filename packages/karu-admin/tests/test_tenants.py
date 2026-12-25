"""The panel shows the rows of every tenant, to those who were meant to see them all."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.auth import ModelUsers
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.validation import Exists, MinLen, Unique, field
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    column_property,
    mapped_column,
    object_session,
    relationship,
)

from karu_admin import AdminPackage, Resource, anyone, in_tenant
from karu_admin.resources import sections_of

_company: ContextVar[int | None] = ContextVar("company", default=None)


@contextmanager
def _in_company(key: int) -> Generator[None]:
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


async def _create(schema: Schema) -> None:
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


def _all(model: type[Any], **options: Any) -> Resource[Any]:
    allowed: dict[str, Any] = dict.fromkeys(
        ("can_view", "can_create", "can_edit", "can_delete"), anyone
    )
    return Resource(model, **{**allowed, **options})


COMPANIES = Resource(Company)
CUSTOMERS = _all(Customer)
INVOICES = _all(Invoice)


@asynccontextmanager
async def _panel(database: str, *resources: Resource[Any]) -> AsyncGenerator[Browser]:
    """The panel with Acme (1) and Bolt (2), which each have a customer with the same key."""
    package = AdminPackage(resources=resources, can_enter=anyone, can_operate=anyone)
    options = app_options(package, Migration(name="m2_companies", up=_create), DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="ada@example.com", password="x"))
        for name in ("Acme", "Bolt"):
            async with db.session() as session:
                session.add(company := Company(name=name))
                await session.flush()
            with _in_company(company.id):
                async with db.session() as session:
                    session.add(customer := Customer(name=f"{name}'s customer"))
                    await session.flush()
                    session.add(Invoice(number=f"{name}-1", customer_id=customer.id))
        with client.without_csrf():
            yield client


async def _rows(model: type[Any]) -> list[Any]:
    with orm.all_tenants():
        async with db.session() as session:
            query = sa.select(model).order_by(model.id).execution_options(with_trashed=True)
            return list(await session.scalars(query))


def _options(html: str, name: str) -> list[str]:
    """Return what a list in the form offers."""
    found = re.search(rf'<select id="field-{name}".*?</select>', html, re.DOTALL)
    return re.findall(r"<option[^>]*>([^<]+)</option>", found[0]) if found else []


async def test_staff_see_the_records_of_every_tenant(database: str) -> None:
    async with _panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        page = await client.get("/admin/data/invoices?sort=number")
        page.assert_see_text_in_order(["Acme-1", "Bolt-1"])
        page.assert_see_text("Company")
        page.assert_see('<a href="/admin/data/companies/show/1">Acme</a>')

        page = await client.get("/admin/data/invoices?q=bolt")
        page.assert_see("Bolt-1").assert_dont_see("Acme-1")
        page = await client.get("/admin/data/invoices?q=2")  # by its key
        page.assert_see("Bolt-1").assert_dont_see("Acme-1")

        page = await client.get("/admin/data/invoices/show/2")
        page.assert_see_text("Bolt-1").assert_see_text("Bolt's customer")


def test_the_tenant_is_listed_even_if_the_model_has_many_columns() -> None:
    names = [listed.name for listed in sections_of([_all(Wide)])["wide"].listed]
    assert len(names) == 7
    assert names[-1] == "company_id"
    chosen = _all(Wide, columns=(Wide.b,))
    assert [listed.name for listed in sections_of([chosen])["wide"].listed] == ["b"]


def test_the_app_must_say_who_sees_every_tenant() -> None:
    for model in (Invoice, Contract, Counted):
        with pytest.raises(ValueError, match=rf"Resource\({model.__name__}, can_view="):
            sections_of([Resource(model)])
    with pytest.raises(ValueError, match="has the tenant mixin"):
        sections_of([Resource(Bare, can_view=anyone)])
    assert sections_of([COMPANIES, Resource(Region)])  # these have no tenant


async def test_someone_else_sees_nothing(database: str) -> None:
    """Also not what others say about these records: titles, choices and matches of a search."""
    nobody = _all(Customer, can_view=lambda _: False)
    async with _panel(database, COMPANIES, nobody, _all(Visit)) as client:
        (await client.get("/admin/data/customers")).assert_status(403)
        (await client.get("/admin/data/customers/show/1")).assert_status(403)
        with orm.all_tenants():
            async with db.session() as session:
                session.add(Visit(customer_id=2))
        page = await client.get("/admin/data/visits?q=bolt")
        page.assert_ok().assert_dont_see("Bolt")
        (await client.get("/admin/data/visits/show/1")).assert_dont_see("Bolt")
        (await client.get("/admin/data/visits/new")).assert_ok().assert_dont_see("Bolt")

        # The answer to a guess is the same for every key that isn't of the person's own tenant.
        for key in ("1", "99"):
            sent = await client.post("/admin/data/visits/new", data={"customer_id": key})
            sent.assert_status(422).assert_see_text("refers to a record that doesn")
        with _in_company(1):
            sent = await client.post("/admin/data/visits/new", data={"customer_id": "2"})
            sent.assert_status(422)
            sent = await client.post("/admin/data/visits/new", data={"customer_id": "1"})
            sent.assert_status(303)


async def test_a_shared_record_can_refer_to_any_tenant(database: str) -> None:
    async with _panel(database, CUSTOMERS, _all(Visit)) as client:
        page = await client.get("/admin/data/visits/new")
        assert _options(page.text, "customer_id") == [
            "Acme&#39;s customer",
            "Bolt&#39;s customer",
        ]
        sent = await client.post("/admin/data/visits/new", data={"customer_id": "2"})
        sent.assert_status(303)
        (await client.get("/admin/data/visits?q=bolt")).assert_see_text("Bolt's customer")


async def test_a_new_record_needs_its_tenant(database: str) -> None:
    async with _panel(database, COMPANIES, CUSTOMERS) as client:
        page = await client.get("/admin/data/customers/new")
        assert _options(page.text, "company_id") == ["Acme", "Bolt"]
        sent = await client.post("/admin/data/customers/new", data={"name": "New"})
        sent.assert_status(422).assert_see('aria-invalid="true"')
        data = {"name": "New", "company_id": "9"}
        (await client.post("/admin/data/customers/new", data=data)).assert_status(422)
        assert len(await _rows(Customer)) == 2

        data = {"name": "New", "company_id": "2"}
        (await client.post("/admin/data/customers/new", data=data)).assert_status(303)
        assert (await _rows(Customer))[-1].company_id == 2


async def test_the_form_first_asks_for_the_tenant(database: str) -> None:
    async with _panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        page = await client.get("/admin/data/invoices/new")
        page.assert_see('method="get"').assert_dont_see("field-number")
        assert _options(page.text, "company_id") == ["Acme", "Bolt"]
        page.assert_dont_see_text("'s customer")

        page = await client.get("/admin/data/invoices/new?company_id=2")
        assert _options(page.text, "customer_id") == ["Bolt&#39;s customer"]
        page.assert_see('<option value="2" selected>Bolt</option>')
        for wrong in ("x", "99999999999999999999", "%00"):
            page = await client.get(f"/admin/data/invoices/new?company_id={wrong}")
            page.assert_status(422).assert_dont_see("field-number")


async def test_a_new_record_refers_to_its_own_tenant(database: str) -> None:
    async with _panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        data = {"number": "2", "company_id": "2", "customer_id": "1"}
        sent = await client.post("/admin/data/invoices/new", data=data)
        sent.assert_status(422).assert_dont_see_text("Acme's customer")
        assert "Bolt&#39;s customer" in _options(sent.text, "customer_id")
        sent = await client.post("/admin/data/invoices/new", data={**data, "customer_id": "2"})
        sent.assert_status(303)
        for wrong in ("x", "99999999999999999999", ""):
            sent = await client.post("/admin/data/invoices/new", data={**data, "company_id": wrong})
            sent.assert_status(422)
        assert len(await _rows(Invoice)) == 3


async def test_a_changed_record_keeps_its_tenant(database: str) -> None:
    async with _panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        page = await client.get("/admin/data/invoices/edit/2")
        page.assert_dont_see("field-company_id").assert_see_text_in_order(["Company", "Bolt"])
        assert _options(page.text, "customer_id") == ["Bolt&#39;s customer"]

        sent = await client.post("/admin/data/invoices/edit/2", data={"customer_id": "1"})
        sent.assert_status(422).assert_see_text("Bolt").assert_dont_see("Acme's customer")
        data = {"number": "B-9", "company_id": "1", "customer_id": ""}
        (await client.post("/admin/data/invoices/edit/2", data=data)).assert_status(303)
        invoice = (await _rows(Invoice))[1]
        assert (invoice.number, invoice.company_id, invoice.customer_id) == ("B-9", 2, None)
        sent = await client.post("/admin/data/invoices/edit/2", data={"customer_id": "2"})
        sent.assert_status(303)


async def test_a_key_of_a_model_that_is_not_shown_is_checked_too(database: str) -> None:
    async with _panel(database, COMPANIES, INVOICES) as client:
        page = await client.get("/admin/data/invoices/edit/2")
        page.assert_see('type="number"')
        sent = await client.post("/admin/data/invoices/edit/2", data={"customer_id": "1"})
        sent.assert_status(422).assert_see("is invalid")
        data = {"number": "3", "company_id": "1", "customer_id": "2"}
        (await client.post("/admin/data/invoices/new", data=data)).assert_status(422)
        sent = await client.post("/admin/data/invoices/new", data={**data, "customer_id": "1"})
        sent.assert_status(303)


async def test_the_tenant_of_the_staff_does_not_matter(database: str) -> None:
    async with _panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        with _in_company(1):
            page = await client.get("/admin/data/invoices")
            page.assert_see("Acme-1").assert_see("Bolt-1")
            data = {"number": "2", "company_id": "2", "customer_id": "2"}
            sent = await client.post("/admin/data/invoices/new", data=data)
            sent.assert_status(303)
            sent = await client.post("/admin/data/invoices/edit/2", data={"number": "3"})
            sent.assert_status(303)
            (await client.post("/admin/data/invoices/delete/2")).assert_status(303)
        assert [(row.number, row.company_id) for row in await _rows(Invoice)] == [
            ("Acme-1", 1),
            ("2", 2),
        ]


async def test_unique_looks_inside_the_tenant(database: str) -> None:
    unique = in_tenant(lambda key: Unique(Invoice, where={"company_id": key}))
    async with _panel(database, _all(Invoice, rules=(field("number", unique),))) as client:
        data = {"number": "Acme-1", "company_id": "1"}
        sent = await client.post("/admin/data/invoices/new", data=data)
        sent.assert_status(422).assert_see("already been taken")
        sent = await client.post("/admin/data/invoices/edit/2", data={"number": "Acme-1"})
        sent.assert_status(303)
        sent = await client.post("/admin/data/invoices/new", data={**data, "company_id": "2"})
        sent.assert_status(422).assert_see("already been taken")
        sent = await client.post("/admin/data/invoices/new", data={**data, "company_id": ""})
        sent.assert_status(422).assert_dont_see("already been taken")


async def test_the_database_decides_what_is_unique_for_all_tenants(database: str) -> None:
    async with _panel(database, INVOICES) as client:
        first = {"number": "7", "code": "X", "company_id": "1"}
        (await client.post("/admin/data/invoices/new", data=first)).assert_status(303)
        second = {**first, "company_id": "2"}
        sent = await client.post("/admin/data/invoices/new", data=second)  # the database refuses
        sent.assert_status(422).assert_see("Another record already has one of these values.")


async def test_a_rule_can_look_at_all_tenants(database: str) -> None:
    everywhere = field("code", in_tenant(lambda _key: Unique(Invoice)))
    async with _panel(database, _all(Invoice, rules=(everywhere,))) as client:
        first = {"number": "7", "code": "X", "company_id": "1"}
        (await client.post("/admin/data/invoices/new", data=first)).assert_status(303)
        second = {**first, "company_id": "2"}
        sent = await client.post("/admin/data/invoices/new", data=second)
        sent.assert_status(422).assert_see("already been taken")


async def test_accounts_of_every_tenant_are_guarded(database: str) -> None:
    package = AdminPackage(resources=(_all(Member),), can_enter=lambda user: user.is_staff)
    options = app_options(package, Migration(name="m2_companies", up=_create), DB_URL=database)
    options = replace(options, users=ModelUsers(Member))
    async with Browser(options) as client, client.refresh_database():
        with orm.all_tenants():
            async with db.session() as session:
                session.add_all([Company(name="Acme"), Company(name="Bolt")])
                await session.flush()
                for company, is_staff in ((1, True), (2, True), (2, False)):
                    session.add(row := Member(email=f"{company}@example.com", is_staff=is_staff))
                    row.company_id = company
                    await session.flush()
        client.acting_as((await _rows(Member))[0])
        with client.without_csrf(), _in_company(1):
            sent = await client.post("/admin/data/members/edit/2", data={"email": "me@example.com"})
            sent.assert_status(403)
            (await client.post("/admin/data/members/delete/2")).assert_status(403)
            sent = await client.post("/admin/data/members/edit/3", data={"is_staff": "true"})
            sent.assert_status(422)
            sent = await client.post("/admin/data/members/edit/3", data={"email": "3@example.com"})
            sent.assert_status(303)


async def test_a_model_that_is_the_tenant_itself(database: str) -> None:
    async with _panel(database, _all(Office), CUSTOMERS, _all(Desk)) as client:
        page = await client.get("/admin/data/offices/new")
        page.assert_ok().assert_dont_see("field-id")
        for name in ("Main", "Side"):
            sent = await client.post("/admin/data/offices/new", data={"name": name})
            sent.assert_status(303)
        (await client.get("/admin/data/offices/edit/2")).assert_ok()
        sent = await client.post("/admin/data/offices/edit/2", data={"name": "Second"})
        sent.assert_status(303)

        # A customer has a tenant of another kind, so the office doesn't limit the choice.
        page = await client.get("/admin/data/desks/new")
        assert _options(page.text, "office_id") == ["Main", "Second"]
        assert len(_options(page.text, "customer_id")) == 2
        data = {"office_id": "1", "customer_id": "2"}
        (await client.post("/admin/data/desks/new", data=data)).assert_status(303)


def test_a_tenant_whose_key_is_the_primary_key_is_asked_for() -> None:
    section = sections_of([_all(Preferences)])["preferences"]
    assert section.create_form is not None
    assert [item.name for item in section.create_form.inputs] == ["company_id", "color"]
    assert section.edit_form is not None
    assert [item.name for item in section.edit_form.inputs] == ["color"]


def test_the_form_asks_for_the_tenant_even_if_fields_leaves_it_out() -> None:
    section = sections_of([_all(Invoice, fields=(Invoice.number,))])["invoices"]
    assert section.create_form is not None
    assert [item.name for item in section.create_form.inputs] == ["company_id", "number"]
    with pytest.raises(ValueError, match=r"Invoice\.company_id, which no form can change"):
        sections_of(
            [Resource(Invoice, can_view=anyone, can_edit=anyone, fields=(Invoice.company_id,))]
        )


async def test_what_a_models_events_add_is_saved_too(database: str) -> None:
    async with _panel(database, _all(Team)) as client:
        data = {"name": "Red", "company_id": "2"}
        (await client.post("/admin/data/teams/new", data=data)).assert_status(303)
        assert [(row.name, row.company_id) for row in await _rows(Draft)] == [("Plan of Red", 2)]


def test_a_rule_that_cannot_know_the_tenant_is_refused() -> None:
    for rule in (Unique(Invoice), Exists(Customer, "id")):
        with pytest.raises(ValueError, match="in_tenant"):
            sections_of([_all(Invoice, rules=(field("number", rule),))])
    with pytest.raises(ValueError, match="in_tenant"):
        sections_of([_all(Company, rules=(field("name", in_tenant(lambda _: MinLen(2))),))])


async def test_deleting_counts_and_removes_what_goes_along(database: str) -> None:
    async with _panel(database, INVOICES) as client:
        with _in_company(2):
            async with db.session() as session:
                session.add_all([Line(invoice_id=2), Line(invoice_id=2)])
        page = await client.get("/admin/data/invoices/delete/2")
        page.assert_ok().assert_see_text("Lines: 2")
        (await client.post("/admin/data/invoices/delete/2")).assert_status(303)
        assert [row.number for row in await _rows(Invoice)] == ["Acme-1"]
        assert await _rows(Line) == []


async def test_a_shared_record_takes_the_rows_of_every_tenant_along(database: str) -> None:
    async with _panel(database, _all(Region)) as client:
        async with db.session() as session:
            session.add(Region(name="North"))
        for company in (1, 2):
            with _in_company(company):
                async with db.session() as session:
                    session.add(customer := Customer(name="Northern", region_id=1))
                    await session.flush()
            with orm.all_tenants():
                async with db.session() as session:
                    session.add(Visit(customer_id=customer.id))
        (await client.get("/admin/data/regions/show/1")).assert_ok()
        sent = await client.post("/admin/data/regions/edit/1", data={"name": "South"})
        sent.assert_status(303)
        page = await client.get("/admin/data/regions/delete/1")
        page.assert_see_text("Customers: 2").assert_see_text("Visits: 2")
        with _in_company(1):  # which must not hide the customer of the other one
            (await client.post("/admin/data/regions/delete/1")).assert_status(303)
        assert [row.name for row in await _rows(Customer)] == ["Acme's customer", "Bolt's customer"]


async def test_a_child_model_with_a_table_of_its_own(database: str) -> None:
    async with _panel(database, COMPANIES, _all(Contract)) as client:
        for company in ("1", "2"):
            data = {"name": f"Deal {company}", "company_id": company, "amount": "5"}
            (await client.post("/admin/data/contracts/new", data=data)).assert_status(303)
        page = await client.get("/admin/data/contracts")
        page.assert_see("Deal 1").assert_see("Deal 2").assert_see("Bolt")
        sent = await client.post("/admin/data/contracts/edit/2", data={"amount": "7"})
        sent.assert_status(303)
        assert [(row.amount, row.company_id) for row in await _rows(Contract)] == [(5, 1), (7, 2)]
        (await client.get("/admin/data/contracts/delete/2")).assert_ok()
        (await client.post("/admin/data/contracts/delete/2")).assert_status(303)
        assert [row.name for row in await _rows(Document)] == ["Deal 1"]


async def test_deleted_records_are_restored(database: str) -> None:
    async with _panel(database, _all(Draft)) as client:
        with _in_company(2):
            async with db.session() as session:
                session.add(Draft(name="Plan"))
        (await client.get("/admin/data/drafts/delete/1")).assert_ok()
        (await client.post("/admin/data/drafts/delete/1")).assert_status(303)
        (await client.get("/admin/data/drafts")).assert_dont_see("Plan")
        (await client.get("/admin/data/drafts?deleted=1")).assert_see("Plan")
        (await client.get("/admin/data/drafts/show/1")).assert_ok()
        (await client.post("/admin/data/drafts/restore/1")).assert_status(303)
        assert (await _rows(Draft))[0].deleted_at is None


async def test_the_history_names_the_records(database: str) -> None:
    async with _panel(database, CUSTOMERS) as client:
        sent = await client.post("/admin/data/customers/edit/2", data={"name": "Renamed"})
        sent.assert_status(303)
        (await client.get("/admin/history")).assert_see("Renamed").assert_see("Changed a record")
        (await client.get("/admin")).assert_ok()


async def test_a_column_that_counts_the_rows_of_tenants(database: str) -> None:
    async with _panel(database, _all(Counted)) as client:
        async with db.session() as session:
            await session.execute(sa.text("insert into counted (id) values (1)"))
        (await client.get("/admin/data/counted/show/1")).assert_ok().assert_see("<dd>2</dd>")


async def test_the_apps_rules_do_not_see_every_tenant(database: str) -> None:
    asked: list[str] = []

    async def rule(*_: Any) -> bool:
        try:
            async with db.session(read_only=True) as session:
                await session.scalar(sa.select(Customer.id))
        except orm.TenantError:
            asked.append("refused")
        else:
            asked.append("answered")
        return True

    async def check(_value: Any) -> bool:
        return await rule()

    allowed = dict.fromkeys(("can_view", "can_create", "can_edit", "can_delete"), rule)
    resource = _all(Invoice, rules=(field("number", check),), **allowed)
    async with _panel(database, COMPANIES, resource) as client:
        await client.get("/admin/data/invoices?q=1")
        await client.get("/admin/data/invoices/show/1")
        data = {"number": "5", "company_id": "1"}
        (await client.post("/admin/data/invoices/new", data=data)).assert_status(303)
        sent = await client.post("/admin/data/invoices/edit/1", data={"number": "6"})
        sent.assert_status(303)
        await client.get("/admin/data/invoices/delete/1")
        (await client.post("/admin/data/invoices/delete/1")).assert_status(303)
    assert set(asked) == {"refused"}
    assert len(asked) > 10
