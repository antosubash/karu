"""The panel shows the rows of every tenant, to those who were meant to see them all."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.auth import ModelUsers
from karu.migrate import Migration
from karu.validation import Exists, MinLen, Unique, field
from tenant_app import (
    COMPANIES,
    CUSTOMERS,
    INVOICES,
    Bare,
    Company,
    Contract,
    Counted,
    Customer,
    Desk,
    Document,
    Draft,
    Invoice,
    Line,
    Member,
    Office,
    Preferences,
    Region,
    Team,
    Visit,
    Wide,
    create_tables,
    in_company,
    offered,
    open_to_all,
    panel,
    rows_of,
)

from karu_admin import AdminPackage, Resource, anyone, in_tenant
from karu_admin.resources import sections_of


async def test_staff_see_the_records_of_every_tenant(database: str) -> None:
    async with panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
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
    names = [listed.name for listed in sections_of([open_to_all(Wide)])["wide"].listed]
    assert len(names) == 7
    assert names[-1] == "company_id"
    chosen = open_to_all(Wide, columns=(Wide.b,))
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
    nobody = open_to_all(Customer, can_view=lambda _: False)
    async with panel(database, COMPANIES, nobody, open_to_all(Visit)) as client:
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
        with in_company(1):
            sent = await client.post("/admin/data/visits/new", data={"customer_id": "2"})
            sent.assert_status(422)
            sent = await client.post("/admin/data/visits/new", data={"customer_id": "1"})
            sent.assert_status(303)


async def test_a_shared_record_can_refer_to_any_tenant(database: str) -> None:
    async with panel(database, CUSTOMERS, open_to_all(Visit)) as client:
        page = await client.get("/admin/data/visits/new")
        assert offered(page.text, "customer_id") == [
            "Acme&#39;s customer",
            "Bolt&#39;s customer",
        ]
        sent = await client.post("/admin/data/visits/new", data={"customer_id": "2"})
        sent.assert_status(303)
        (await client.get("/admin/data/visits?q=bolt")).assert_see_text("Bolt's customer")


async def test_a_new_record_needs_its_tenant(database: str) -> None:
    async with panel(database, COMPANIES, CUSTOMERS) as client:
        page = await client.get("/admin/data/customers/new")
        assert offered(page.text, "company_id") == ["Acme", "Bolt"]
        sent = await client.post("/admin/data/customers/new", data={"name": "New"})
        sent.assert_status(422).assert_see('aria-invalid="true"')
        data = {"name": "New", "company_id": "9"}
        (await client.post("/admin/data/customers/new", data=data)).assert_status(422)
        assert len(await rows_of(Customer)) == 2

        data = {"name": "New", "company_id": "2"}
        (await client.post("/admin/data/customers/new", data=data)).assert_status(303)
        assert (await rows_of(Customer))[-1].company_id == 2


async def test_the_form_first_asks_for_the_tenant(database: str) -> None:
    async with panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        page = await client.get("/admin/data/invoices/new")
        page.assert_see('method="get"').assert_dont_see("field-number")
        assert offered(page.text, "company_id") == ["Acme", "Bolt"]
        page.assert_dont_see_text("'s customer")

        page = await client.get("/admin/data/invoices/new?company_id=2")
        assert offered(page.text, "customer_id") == ["Bolt&#39;s customer"]
        page.assert_see('<option value="2" selected>Bolt</option>')
        for wrong, status in (("x", 422), ("99999999999999999999", 422), ("%00", 400)):
            page = await client.get(f"/admin/data/invoices/new?company_id={wrong}")
            page.assert_status(status).assert_dont_see("field-number")


async def test_a_new_record_refers_to_its_own_tenant(database: str) -> None:
    async with panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        data = {"number": "2", "company_id": "2", "customer_id": "1"}
        sent = await client.post("/admin/data/invoices/new", data=data)
        sent.assert_status(422).assert_dont_see_text("Acme's customer")
        assert "Bolt&#39;s customer" in offered(sent.text, "customer_id")
        sent = await client.post("/admin/data/invoices/new", data={**data, "customer_id": "2"})
        sent.assert_status(303)
        for wrong in ("x", "99999999999999999999", ""):
            sent = await client.post("/admin/data/invoices/new", data={**data, "company_id": wrong})
            sent.assert_status(422)
        assert len(await rows_of(Invoice)) == 3


async def test_a_changed_record_keeps_its_tenant(database: str) -> None:
    async with panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        page = await client.get("/admin/data/invoices/edit/2")
        page.assert_dont_see("field-company_id").assert_see_text_in_order(["Company", "Bolt"])
        assert offered(page.text, "customer_id") == ["Bolt&#39;s customer"]

        sent = await client.post("/admin/data/invoices/edit/2", data={"customer_id": "1"})
        sent.assert_status(422).assert_see_text("Bolt").assert_dont_see("Acme's customer")
        data = {"number": "B-9", "company_id": "1", "customer_id": ""}
        (await client.post("/admin/data/invoices/edit/2", data=data)).assert_status(303)
        invoice = (await rows_of(Invoice))[1]
        assert (invoice.number, invoice.company_id, invoice.customer_id) == ("B-9", 2, None)
        sent = await client.post("/admin/data/invoices/edit/2", data={"customer_id": "2"})
        sent.assert_status(303)


async def test_a_key_of_a_model_that_is_not_shown_is_checked_too(database: str) -> None:
    async with panel(database, COMPANIES, INVOICES) as client:
        page = await client.get("/admin/data/invoices/edit/2")
        page.assert_see('type="number"')
        sent = await client.post("/admin/data/invoices/edit/2", data={"customer_id": "1"})
        sent.assert_status(422).assert_see("is invalid")
        data = {"number": "3", "company_id": "1", "customer_id": "2"}
        (await client.post("/admin/data/invoices/new", data=data)).assert_status(422)
        sent = await client.post("/admin/data/invoices/new", data={**data, "customer_id": "1"})
        sent.assert_status(303)


async def test_the_tenant_of_the_staff_does_not_matter(database: str) -> None:
    async with panel(database, COMPANIES, CUSTOMERS, INVOICES) as client:
        with in_company(1):
            page = await client.get("/admin/data/invoices")
            page.assert_see("Acme-1").assert_see("Bolt-1")
            data = {"number": "2", "company_id": "2", "customer_id": "2"}
            sent = await client.post("/admin/data/invoices/new", data=data)
            sent.assert_status(303)
            sent = await client.post("/admin/data/invoices/edit/2", data={"number": "3"})
            sent.assert_status(303)
            (await client.post("/admin/data/invoices/delete/2")).assert_status(303)
        assert [(row.number, row.company_id) for row in await rows_of(Invoice)] == [
            ("Acme-1", 1),
            ("2", 2),
        ]


async def test_unique_looks_inside_the_tenant(database: str) -> None:
    unique = in_tenant(lambda key: Unique(Invoice, where={"company_id": key}))
    async with panel(database, open_to_all(Invoice, rules=(field("number", unique),))) as client:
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
    async with panel(database, INVOICES) as client:
        first = {"number": "7", "code": "X", "company_id": "1"}
        (await client.post("/admin/data/invoices/new", data=first)).assert_status(303)
        second = {**first, "company_id": "2"}
        sent = await client.post("/admin/data/invoices/new", data=second)  # the database refuses
        sent.assert_status(422).assert_see("Another record already has one of these values.")


async def test_a_rule_can_look_at_all_tenants(database: str) -> None:
    everywhere = field("code", in_tenant(lambda _key: Unique(Invoice)))
    async with panel(database, open_to_all(Invoice, rules=(everywhere,))) as client:
        first = {"number": "7", "code": "X", "company_id": "1"}
        (await client.post("/admin/data/invoices/new", data=first)).assert_status(303)
        second = {**first, "company_id": "2"}
        sent = await client.post("/admin/data/invoices/new", data=second)
        sent.assert_status(422).assert_see("already been taken")


async def test_accounts_of_every_tenant_are_guarded(database: str) -> None:
    package = AdminPackage(resources=(open_to_all(Member),), can_enter=lambda user: user.is_staff)
    options = app_options(
        package, Migration(name="m2_companies", up=create_tables), DB_URL=database
    )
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
        client.acting_as((await rows_of(Member))[0])
        with client.without_csrf(), in_company(1):
            sent = await client.post("/admin/data/members/edit/2", data={"email": "me@example.com"})
            sent.assert_status(403)
            (await client.post("/admin/data/members/delete/2")).assert_status(403)
            sent = await client.post("/admin/data/members/edit/3", data={"is_staff": "true"})
            sent.assert_status(422)
            sent = await client.post("/admin/data/members/edit/3", data={"email": "3@example.com"})
            sent.assert_status(303)


async def test_a_model_that_is_the_tenant_itself(database: str) -> None:
    desks = open_to_all(Desk, across_tenants=(Desk.customer_id,))
    async with panel(database, open_to_all(Office), CUSTOMERS, desks) as client:
        page = await client.get("/admin/data/offices/new")
        page.assert_ok().assert_dont_see("field-id")
        for name in ("Main", "Side"):
            sent = await client.post("/admin/data/offices/new", data={"name": name})
            sent.assert_status(303)
        (await client.get("/admin/data/offices/edit/2")).assert_ok()
        sent = await client.post("/admin/data/offices/edit/2", data={"name": "Second"})
        sent.assert_status(303)

        # A customer has a tenant of another kind, and the app says that this is fine.
        page = await client.get("/admin/data/desks/new")
        assert offered(page.text, "office_id") == ["Main", "Second"]
        assert len(offered(page.text, "customer_id")) == 2
        data = {"office_id": "1", "customer_id": "2"}
        (await client.post("/admin/data/desks/new", data=data)).assert_status(303)


def test_a_tenant_whose_key_is_the_primary_key_is_asked_for() -> None:
    section = sections_of([open_to_all(Preferences)])["preferences"]
    assert section.create_form is not None
    assert [item.name for item in section.create_form.inputs] == ["company_id", "color"]
    assert section.edit_form is not None
    assert [item.name for item in section.edit_form.inputs] == ["color"]


def test_the_form_asks_for_the_tenant_even_if_fields_leaves_it_out() -> None:
    section = sections_of([open_to_all(Invoice, fields=(Invoice.number,))])["invoices"]
    assert section.create_form is not None
    assert [item.name for item in section.create_form.inputs] == ["company_id", "number"]
    with pytest.raises(ValueError, match=r"Invoice\.company_id, which no form can change"):
        sections_of(
            [Resource(Invoice, can_view=anyone, can_edit=anyone, fields=(Invoice.company_id,))]
        )


async def test_what_a_models_events_add_is_saved_too(database: str) -> None:
    async with panel(database, open_to_all(Team)) as client:
        data = {"name": "Red", "company_id": "2"}
        (await client.post("/admin/data/teams/new", data=data)).assert_status(303)
        assert [(row.name, row.company_id) for row in await rows_of(Draft)] == [("Plan of Red", 2)]


def test_a_rule_that_cannot_know_the_tenant_is_refused() -> None:
    for rule in (Unique(Invoice), Exists(Customer, "id")):
        with pytest.raises(ValueError, match="in_tenant"):
            sections_of([open_to_all(Invoice, rules=(field("number", rule),))])
    with pytest.raises(ValueError, match="in_tenant"):
        sections_of([open_to_all(Company, rules=(field("name", in_tenant(lambda _: MinLen(2))),))])


async def test_deleting_counts_and_removes_what_goes_along(database: str) -> None:
    async with panel(database, INVOICES) as client:
        with in_company(2):
            async with db.session() as session:
                session.add_all([Line(invoice_id=2), Line(invoice_id=2)])
        page = await client.get("/admin/data/invoices/delete/2")
        page.assert_ok().assert_see_text("Lines: 2")
        (await client.post("/admin/data/invoices/delete/2")).assert_status(303)
        assert [row.number for row in await rows_of(Invoice)] == ["Acme-1"]
        assert await rows_of(Line) == []


async def test_a_shared_record_takes_the_rows_of_every_tenant_along(database: str) -> None:
    async with panel(database, open_to_all(Region)) as client:
        async with db.session() as session:
            session.add(Region(name="North"))
        for company in (1, 2):
            with in_company(company):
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
        with in_company(1):  # which must not hide the customer of the other one
            (await client.post("/admin/data/regions/delete/1")).assert_status(303)
        assert [row.name for row in await rows_of(Customer)] == [
            "Acme's customer",
            "Bolt's customer",
        ]


async def test_a_child_model_with_a_table_of_its_own(database: str) -> None:
    async with panel(database, COMPANIES, open_to_all(Contract)) as client:
        for company in ("1", "2"):
            data = {"name": f"Deal {company}", "company_id": company, "amount": "5"}
            (await client.post("/admin/data/contracts/new", data=data)).assert_status(303)
        page = await client.get("/admin/data/contracts")
        page.assert_see("Deal 1").assert_see("Deal 2").assert_see("Bolt")
        sent = await client.post("/admin/data/contracts/edit/2", data={"amount": "7"})
        sent.assert_status(303)
        assert [(row.amount, row.company_id) for row in await rows_of(Contract)] == [(5, 1), (7, 2)]
        (await client.get("/admin/data/contracts/delete/2")).assert_ok()
        (await client.post("/admin/data/contracts/delete/2")).assert_status(303)
        assert [row.name for row in await rows_of(Document)] == ["Deal 1"]


async def test_deleted_records_are_restored(database: str) -> None:
    async with panel(database, open_to_all(Draft)) as client:
        with in_company(2):
            async with db.session() as session:
                session.add(Draft(name="Plan"))
        (await client.get("/admin/data/drafts/delete/1")).assert_ok()
        (await client.post("/admin/data/drafts/delete/1")).assert_status(303)
        (await client.get("/admin/data/drafts")).assert_dont_see("Plan")
        (await client.get("/admin/data/drafts?deleted=1")).assert_see("Plan")
        (await client.get("/admin/data/drafts/show/1")).assert_ok()
        (await client.post("/admin/data/drafts/restore/1")).assert_status(303)
        assert (await rows_of(Draft))[0].deleted_at is None


async def test_the_history_names_the_records(database: str) -> None:
    async with panel(database, CUSTOMERS) as client:
        sent = await client.post("/admin/data/customers/edit/2", data={"name": "Renamed"})
        sent.assert_status(303)
        (await client.get("/admin/history")).assert_see("Renamed").assert_see("Changed a record")
        (await client.get("/admin")).assert_ok()


async def test_a_column_that_counts_the_rows_of_tenants(database: str) -> None:
    async with panel(database, open_to_all(Counted)) as client:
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
    resource = open_to_all(Invoice, rules=(field("number", check),), **allowed)
    async with panel(database, COMPANIES, resource) as client:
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
