"""The panel follows the keys and relations between shared rows and those of tenants."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa
from karu import db, orm
from karu.validation import Email, MinLen, Unique, field
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    aliased,
    column_property,
    foreign,
    mapped_column,
    relationship,
)
from tenant_app import (
    COMPANIES,
    Base,
    Company,
    CompanyOwned,
    Customer,
    Desk,
    Draft,
    Invoice,
    Office,
    in_company,
    offered,
    open_to_all,
    panel,
    rows_of,
)

from karu_admin import Resource, Upload, anyone, in_tenant
from karu_admin.resources import sections_of


class Order(CompanyOwned, Base):
    __tablename__ = "orders"
    __table_args__ = (sa.UniqueConstraint("company_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True, init=False)


AnyOrder = aliased(Order)


class Product(CompanyOwned, Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Item(CompanyOwned, Base):
    """Refers to the company only by way of its order."""

    __tablename__ = "items"
    __table_args__ = (
        sa.ForeignKeyConstraint(["company_id", "order_id"], ["orders.company_id", "orders.id"]),
    )

    company_id: Mapped[int] = mapped_column(init=False)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    order_id: Mapped[int]
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.id"))


class _Keeps(orm.TenantOwned, kw_only=True, eq=False, repr=False):
    """Knows its company without the mixin of the others."""

    __tenant_column__ = "company_id"
    company_id: Mapped[int]

    @classmethod
    def current_tenant(cls) -> int:
        return CompanyOwned.current_tenant()


class Kept(_Keeps, Base):
    __tablename__ = "kept"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    company_id: Mapped[int]
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.id"))


class KeptAlone(_Keeps, Base):
    __tablename__ = "singles"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    company_id: Mapped[int] = mapped_column(unique=True)
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.id"))


class KeptByKey(_Keeps, Base):
    __tablename__ = "keyed"

    company_id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.id"))


class Seat(CompanyOwned, Base):
    """Has a key of two columns, which says nothing of the company."""

    __tablename__ = "seats"
    __table_args__ = (sa.UniqueConstraint("branch", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    branch: Mapped[str]
    number: Mapped[int]


class Booking(CompanyOwned, Base):
    __tablename__ = "bookings"
    __table_args__ = (
        sa.ForeignKeyConstraint(["branch", "number"], ["seats.branch", "seats.number"]),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    branch: Mapped[str]
    number: Mapped[int]


class Either(CompanyOwned, Base):
    """Has one column for two models."""

    __tablename__ = "either"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    ref: Mapped[int] = mapped_column(sa.ForeignKey("customers.id"), sa.ForeignKey("products.id"))


class Related(CompanyOwned, Base):
    """Says what its columns refer to with relations only, once from each side."""

    __tablename__ = "related"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    product_id: Mapped[int]
    order_id: Mapped[int]
    product: Mapped[Product] = relationship(
        primaryjoin=lambda: foreign(Related.product_id) == Product.id, init=False
    )


class RelatedOrder(CompanyOwned, Base):
    __tablename__ = "related_orders"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    related: Mapped[list[Related]] = relationship(
        primaryjoin=lambda: foreign(Related.order_id) == RelatedOrder.id, init=False
    )


class Twice(CompanyOwned, Base):
    """Names one order with two foreign keys, one of them with the company in it."""

    __tablename__ = "twice"
    __table_args__ = (
        sa.ForeignKeyConstraint(["company_id", "order_id"], ["orders.company_id", "orders.id"]),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    order_id: Mapped[int] = mapped_column(sa.ForeignKey("orders.id"))


class CompanyKey(sa.TypeDecorator[int]):
    impl = sa.Integer
    cache_ok = True


class Typed(CompanyOwned, Base):
    """Has a type of the app for the key of the company, over the same one of the database."""

    __tablename__ = "typed"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    company_id: Mapped[int] = mapped_column(CompanyKey, init=False)
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.id"))


class Asset(CompanyOwned, Base):
    """Has a key that people choose."""

    __tablename__ = "assets"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "asset"}  # noqa: RUF012

    code: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(init=False)


class Truck(Asset):
    __tablename__ = "trucks"
    __mapper_args__ = {"polymorphic_identity": "truck"}  # noqa: RUF012

    code: Mapped[str] = mapped_column(sa.ForeignKey("assets.code"), primary_key=True)
    wheels: Mapped[int]


class Ship(Asset):
    """Has another name for the same key."""

    __tablename__ = "ships"
    __mapper_args__ = {"polymorphic_identity": "ship"}  # noqa: RUF012

    ship_code: Mapped[str] = mapped_column(sa.ForeignKey("assets.code"), primary_key=True)


class Van(Asset):
    """Says itself which of its two keys to the parent is its own."""

    __tablename__ = "vans"

    code: Mapped[str] = mapped_column(sa.ForeignKey("assets.code"), primary_key=True)
    spare_code: Mapped[str] = mapped_column(sa.ForeignKey("assets.code"))

    __mapper_args__ = {  # noqa: RUF012
        "polymorphic_identity": "van",
        "inherit_condition": code == Asset.code,
    }


class Anything:
    """Reads the rows of two models with a tenant."""

    id: Any


class Sum:
    """Has a key that the database computes."""

    number: Any


_anything = sa.union_all(sa.select(Order.id), sa.select(Product.id)).subquery("anything")
_sums = sa.select(sa.func.coalesce(Product.id, 0).label("number")).subquery("sums")
Base.registry.map_imperatively(Anything, _anything, primary_key=[_anything.c.id])
Base.registry.map_imperatively(Sum, _sums, primary_key=[_sums.c.number])


class Glance(CompanyOwned, Base):
    __tablename__ = "glances"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    thing_id: Mapped[int]
    sum_id: Mapped[int]
    thing: Mapped[Anything] = relationship(
        primaryjoin=lambda: foreign(Glance.thing_id) == Anything.id, viewonly=True, init=False
    )
    sum: Mapped[Sum] = relationship(
        primaryjoin=lambda: foreign(Glance.sum_id) == Sum.number, viewonly=True, init=False
    )


class Trip(CompanyOwned, Base):
    """Names a truck by a key to its parent model, or the reverse."""

    __tablename__ = "trips"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    asset_code: Mapped[str] = mapped_column(sa.ForeignKey("assets.code"))
    truck_code: Mapped[str] = mapped_column(sa.ForeignKey("trucks.code"))
    truck: Mapped[Truck] = relationship(
        primaryjoin=lambda: foreign(Trip.asset_code) == Truck.code, init=False
    )
    asset: Mapped[Asset] = relationship(
        primaryjoin=lambda: foreign(Trip.truck_code) == Asset.code, init=False
    )


class Tag(CompanyOwned, Base):
    """Has two columns that only relations of a shared model explain, one with an alias."""

    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    label_id: Mapped[int]
    product_id: Mapped[int]
    order_id: Mapped[int]


class Label(Base):
    __tablename__ = "labels"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    products: Mapped[list[Product]] = relationship(
        secondary=lambda: Tag.__table__,
        primaryjoin=lambda: Label.id == foreign(Tag.label_id),
        secondaryjoin=lambda: foreign(Tag.product_id) == Product.id,
        viewonly=True,
        init=False,
    )
    orders: Mapped[list[Order]] = relationship(
        lambda: AnyOrder,
        secondary=lambda: Tag.__table__,
        primaryjoin=lambda: Label.id == foreign(Tag.label_id),
        secondaryjoin=lambda: foreign(Tag.order_id) == AnyOrder.id,
        viewonly=True,
        init=False,
    )


class Named(orm.TenantOwned, Base):
    """Has a tenant with a name for a key, which PostgreSQL can't compare with a number."""

    __tablename__ = "named"
    __tenant_column__ = "owner"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    owner: Mapped[str]
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.id"))

    @classmethod
    def current_tenant(cls) -> str:
        raise orm.TenantError("Nobody was chosen.")


class Loose(orm.TenantOwned, Base):
    """Belongs to nobody in particular until someone claims it."""

    __tablename__ = "loose"
    __tenant_column__ = "company_id"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    company_id: Mapped[str | None] = mapped_column(init=False)

    @classmethod
    def current_tenant(cls) -> str:
        raise orm.TenantError("No company was chosen.")


class Computed(orm.TenantOwned, Base):
    """Has a tenant that the form can't ask for."""

    __tablename__ = "computed"
    __tenant_column__ = "company_id"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    company_id: Mapped[bytes] = mapped_column(init=False)

    @classmethod
    def current_tenant(cls) -> bytes:
        raise orm.TenantError("No company was chosen.")


class Area(Base):
    """A shared row that leads to rows of tenants in every way but directly."""

    __tablename__ = "areas"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "area"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str] = mapped_column(init=False)
    name: Mapped[str]
    parent_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"), default=None)
    parent: Mapped[Area | None] = relationship(remote_side=[id], lazy="selectin", init=False)
    notes: Mapped[list[Note]] = relationship(lazy="selectin", init=False)
    shops: Mapped[list[Shop]] = relationship(lazy="selectin", init=False)
    totals: Mapped[list[Total]] = relationship(lazy="joined", init=False)
    tallies: Mapped[list[Tally]] = relationship(lazy="selectin", init=False)
    companies: Mapped[list[Company]] = relationship(
        secondary=lambda: Shelf.__table__, viewonly=True, lazy="selectin", init=False
    )
    ranked: Mapped[list[Note]] = relationship(
        viewonly=True,
        lazy="selectin",
        init=False,
        order_by=lambda: sa.select(sa.func.count(Customer.id)).scalar_subquery(),
    )


class Harbor(Area):
    """A child of a shared model, in the same table."""

    __mapper_args__ = {  # noqa: RUF012
        "polymorphic_identity": "harbor",
        "polymorphic_load": "inline",
    }

    boats: Mapped[list[Boat]] = relationship(lazy="selectin", init=False)
    customers: Mapped[int] = column_property(
        sa.select(sa.func.count(Customer.id)).scalar_subquery()
    )


class Boat(CompanyOwned, Base):
    __tablename__ = "boats"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    area_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"))


class Note(Base):
    """Belongs to an area, and to no tenant."""

    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    area_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"))


class Shop(Base):
    __tablename__ = "shops"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    area_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"))
    shelves: Mapped[list[Shelf]] = relationship(lazy="selectin", init=False)


class Shelf(CompanyOwned, Base):
    __tablename__ = "shelves"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    shop_id: Mapped[int | None] = mapped_column(sa.ForeignKey("shops.id"), default=None)
    area_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"), default=None)


class Total(Base):
    __tablename__ = "totals"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    area_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"))
    customers: Mapped[int] = column_property(
        sa.select(sa.func.count(Customer.id)).scalar_subquery()
    )


class Tally(Base):
    """Keeps its count for whoever asks for it, as the panel does."""

    __tablename__ = "tallies"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    area_id: Mapped[int | None] = mapped_column(sa.ForeignKey("areas.id"))
    customers: Mapped[int] = column_property(
        sa.select(sa.func.count(Customer.id)).scalar_subquery(), deferred=True
    )


class Author(Base):
    """A shared row that brings rows of tenants along."""

    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    memberships: Mapped[list[Membership]] = relationship(lazy="selectin", init=False)


class Membership(CompanyOwned, Base):
    __tablename__ = "memberships"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    author_id: Mapped[int | None] = mapped_column(sa.ForeignKey("authors.id"))


class Post(Base):
    """A shared row whose event needs its author."""

    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    author_id: Mapped[int | None] = mapped_column(sa.ForeignKey("authors.id"))
    author: Mapped[Author | None] = relationship(lazy="joined", init=False)

    def before_update(self) -> None:
        if self.author is not None:
            self.title = f"{self.title} by {self.author.name}"


class Street(Base):
    """A shared row that only brings rows of tenants while it is deleted."""

    __tablename__ = "streets"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    houses: Mapped[list[House]] = relationship(init=False)


class House(Base):
    __tablename__ = "houses"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    street_id: Mapped[int | None] = mapped_column(sa.ForeignKey("streets.id"))
    tenants: Mapped[list[Lodger]] = relationship(lazy="selectin", init=False)


class Lodger(CompanyOwned, Base):
    __tablename__ = "lodgers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    house_id: Mapped[int | None] = mapped_column(sa.ForeignKey("houses.id"))


class Badge(orm.SoftDeletes, Base):
    """A shared row that keeps a customer to itself, and tells what its events see."""

    __tablename__ = "badges"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    customer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("customers.id"), default=None)
    customer: Mapped[Customer | None] = relationship(
        cascade="all, delete-orphan", single_parent=True, init=False
    )

    async def after_create(self) -> None:
        await _note_what_is_seen("create")

    async def after_update(self) -> None:
        await _note_what_is_seen("update")

    async def after_delete(self) -> None:
        await _note_what_is_seen("delete")

    async def after_restore(self) -> None:
        await _note_what_is_seen("restore")


class Sign(Base):
    """A shared row without relations, which tells what its events see."""

    __tablename__ = "signs"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]

    async def after_create(self) -> None:
        await _note_what_is_seen("create")

    async def after_delete(self) -> None:
        await _note_what_is_seen("delete")


_seen: list[tuple[str, int]] = []


async def _note_what_is_seen(event: str) -> None:
    async with db.session() as session:
        _seen.append((event, len((await session.scalars(sa.select(Invoice.id))).all())))


async def _create_tables(*models: type[Any]) -> None:
    async with db.session() as session:
        connection = await session.connection()
        for model in models:
            await connection.run_sync(sa.inspect(model).local_table.create)


async def _add(*records: object) -> None:
    with orm.all_tenants():
        async with db.session() as session:
            session.add_all(records)


async def test_a_rule_runs_for_a_new_tenant(database: str) -> None:
    """The form of a model that is a tenant itself has no field for it, so nothing refuses it."""
    keys: list[Any] = []

    def unique(key: Any) -> Unique:
        keys.append(key)
        return Unique(Office)

    async with panel(database, open_to_all(Office, rules=(field("name", in_tenant(unique)),))) as c:
        for status in (303, 422):
            sent = await c.post("/admin/data/offices/new", data={"name": "Main"})
            sent.assert_status(status)
        assert keys == [None, None]
        assert [office.name for office in await rows_of(Office)] == ["Main"]


async def test_a_rule_runs_for_a_record_without_a_tenant(database: str) -> None:
    unique = in_tenant(lambda key: Unique(Loose, where={"company_id": key}))
    rules = (field("name", unique),)
    async with panel(database, open_to_all(Loose, rules=rules)) as client:
        await _create_tables(Loose)
        await _add(Loose(name="a"), Loose(name="b"), owned := Loose(name="c"))
        with orm.all_tenants():
            async with db.session() as session:
                query = sa.update(Loose).where(Loose.name == owned.name)
                await session.execute(query.values(company_id="x"))
        sent = await client.post("/admin/data/loose/edit/2", data={"name": "a"})
        sent.assert_status(422).assert_see("already been taken")
        sent = await client.post("/admin/data/loose/edit/2", data={"name": "c"})
        sent.assert_status(303)


async def test_a_tenant_that_cannot_be_read_is_refused() -> None:
    """SQLite would store it, after a form in which the rules for the tenant had to wait."""
    refuse = in_tenant(lambda _key: MinLen(5))
    async with panel(
        "sqlite+aiosqlite:///:memory:", open_to_all(Loose, rules=(field("name", refuse),))
    ) as client:
        await _create_tables(Loose)
        data = {"name": "a", "company_id": "x\x00"}
        sent = await client.post("/admin/data/loose/new", data=data)
        sent.assert_status(422)
        assert await rows_of(Loose) == []


def test_a_form_that_cannot_ask_for_the_tenant_is_refused() -> None:
    with pytest.raises(ValueError, match=r"can't create a Computed: .*'company_id'"):
        sections_of([open_to_all(Computed)])


@pytest.mark.parametrize("model", [Kept, KeptAlone, KeptByKey])
async def test_no_shape_of_the_tenant_turns_the_check_off(model: Any, database: str) -> None:
    """The panel doesn't guess from it what kind of tenant a record has."""
    async with panel(database, COMPANIES, open_to_all(Product), open_to_all(model)) as client:
        await _create_tables(Product, model)
        for company in (1, 2):
            with in_company(company):
                async with db.session() as session:
                    session.add(Product(name=f"Product {company}"))
        address = f"/admin/data/{model.__tablename__}/new"
        for product, status in (("2", 422), ("1", 303)):
            sent = await client.post(address, data={"company_id": "1", "product_id": product})
            sent.assert_status(status)


@pytest.mark.parametrize(
    ("model", "names", "why"),
    [
        (Booking, (Booking.branch, Booking.number), "only a part of the key"),
        (Either, (Either.ref,), "several models with a tenant"),
        (Glance, (Glance.thing_id,), "several models with a tenant"),
        (Named, (Named.product_id,), "a key of another type"),
    ],
)
def test_a_reference_that_cannot_be_checked_stops_the_app(model: Any, names: Any, why: str) -> None:
    with pytest.raises(ValueError, match=rf"{names[0]} stays in the tenant of the record: .*{why}"):
        sections_of([open_to_all(model)])
    assert sections_of([open_to_all(model, across_tenants=names)])


@pytest.mark.parametrize("model", [Twice, Typed, Trip])
def test_a_reference_that_can_be_checked_does_not_stop_the_app(model: Any) -> None:
    assert sections_of([Resource(model, can_view=anyone, can_edit=anyone)])


async def test_a_relation_without_a_foreign_key_is_a_reference_too(database: str) -> None:
    async with panel(database, COMPANIES, open_to_all(Related)) as client:
        await _create_tables(Product, RelatedOrder, Related)
        for company in (1, 2):
            with in_company(company):
                async with db.session() as session:
                    session.add_all([Product(name=f"Product {company}"), RelatedOrder()])
        for product, order, status in (("2", "1", 422), ("1", "2", 422), ("1", "1", 303)):
            data = {"company_id": "1", "product_id": product, "order_id": order}
            (await client.post("/admin/data/related/new", data=data)).assert_status(status)


async def test_a_relation_of_a_shared_model_can_say_what_a_column_refers_to(database: str) -> None:
    async with panel(database, COMPANIES, open_to_all(Tag)) as client:
        await _create_tables(Product, Order, Label, Tag)
        for company in (1, 2):
            with in_company(company):
                async with db.session() as session:
                    session.add_all([Product(name=f"Product {company}"), Order()])
        for product, order, status in (("2", "1", 422), ("1", "2", 422), ("1", "1", 303)):
            data = {"company_id": "1", "label_id": "1", "product_id": product, "order_id": order}
            (await client.post("/admin/data/tags/new", data=data)).assert_status(status)


async def test_a_record_of_a_child_model_keeps_to_the_tenant(database: str) -> None:
    async with panel(database, COMPANIES, open_to_all(Trip)) as client:
        await _create_tables(Asset, Truck, Trip)
        for company in (1, 2):
            with in_company(company):
                async with db.session() as session:
                    session.add(Truck(code=f"truck {company}", wheels=4))
        for asset, truck, status in (("2", "1", 422), ("1", "2", 422), ("1", "1", 303)):
            data = {"asset_code": f"truck {asset}", "truck_code": f"truck {truck}"}
            sent = await client.post("/admin/data/trips/new", data={"company_id": "1", **data})
            sent.assert_status(status)


@pytest.mark.parametrize("more", [(), (open_to_all(Asset),)])
async def test_the_key_of_a_child_model_refers_to_nothing(more: Any, database: str) -> None:
    resources = [open_to_all(model) for model in (Truck, Ship, Van)]
    async with panel(database, COMPANIES, *resources, *more) as client:
        await _create_tables(Asset, Truck, Ship, Van)
        data = {"company_id": "1", "code": "a", "wheels": "4"}
        (await client.post("/admin/data/trucks/new", data=data)).assert_status(303)
        with in_company(2):
            async with db.session() as session:
                session.add(Truck(code="z", wheels=4))
        for spare, status in (("z", 422), ("a", 303)):
            data = {"company_id": "1", "code": "c", "spare_code": spare}
            (await client.post("/admin/data/vans/new", data=data)).assert_status(status)
        data = {"company_id": "1", "code": "b", "ship_code": "b"}
        (await client.post("/admin/data/ships/new", data=data)).assert_status(303)


def test_a_reference_across_tenants_is_one() -> None:
    for field_of in (Desk.office_id, Desk.id):
        with pytest.raises(ValueError, match=r"across_tenants= names Desk\.\w+, which is no"):
            sections_of([open_to_all(Desk, across_tenants=(field_of,))])
    with pytest.raises(ValueError, match=r"names Badge\.customer_id, which is no reference"):
        sections_of([open_to_all(Badge, across_tenants=(Badge.customer_id,))])


async def test_a_key_with_the_company_in_it_keeps_the_others_in_the_company(database: str) -> None:
    async with panel(database, COMPANIES, open_to_all(Product), open_to_all(Item)) as client:
        await _create_tables(Order, Product, Item)
        for company in (1, 2):
            with in_company(company):
                async with db.session() as session:
                    session.add_all([Order(), Product(name=f"Product {company}")])
        page = await client.get("/admin/data/items/new?company_id=2")
        assert offered(page.text, "product_id") == ["Product 2"]
        data = {"company_id": "2", "order_id": "2", "product_id": "1"}
        (await client.post("/admin/data/items/new", data=data)).assert_status(422)
        sent = await client.post("/admin/data/items/new", data={**data, "product_id": "2"})
        sent.assert_status(303)
        sent = await client.post("/admin/data/items/edit/1", data={"product_id": "1"})
        sent.assert_status(422)


async def test_a_shared_record_comes_without_what_leads_to_tenants(database: str) -> None:
    loaded: list[set[str]] = []

    def rule(_user: Any, area: Any = None) -> bool:
        if area is not None:
            loaded.append(set(sa.inspect(area).mapper.attrs.keys()) - sa.inspect(area).unloaded)
        return True

    resource = open_to_all(Area, can_edit=rule, can_delete=rule)
    async with panel(database, resource) as client:
        await _create_tables(Area, Boat, Note, Shop, Shelf, Total, Tally)
        await _add(Area(name="North"), Harbor(name="Docks"))  # ty: ignore[missing-argument]
        await _add(*(Note(area_id=key) for key in (1, 2)), *(Shop(area_id=key) for key in (1, 2)))
        kinds: tuple[Any, ...] = (Total, Tally)
        await _add(*(kind(area_id=key) for kind in kinds for key in (1, 2)))
        for key in (1, 2):
            for page in ("show", "edit", "delete"):
                (await client.get(f"/admin/data/areas/{page}/{key}")).assert_ok()
            sent = await client.post(f"/admin/data/areas/edit/{key}", data={"name": "New"})
            sent.assert_status(303)
        columns = {"id", "kind", "name", "parent_id"}
        # An area can lead to its parent, which leads to the rest.
        assert all(names == {*columns, "notes", "shops", "totals", "tallies"} for names in loaded)
        assert len(loaded) == 10
        for key in (1, 2):
            (await client.post(f"/admin/data/areas/delete/{key}")).assert_status(303)
        assert await rows_of(Area) == []


@pytest.mark.parametrize("second", ["joined", False, "selectin", "subquery", "immediate"])
@pytest.mark.parametrize("first", ["joined", False, "selectin", "subquery", "immediate"])
async def test_no_way_to_load_relations_reaches_tenants(first: Any, second: Any) -> None:
    class Own(orm.Model, DeclarativeBase):
        pass

    class First(Own):
        __tablename__ = "first"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        name: Mapped[str]
        seconds: Mapped[list[Second]] = relationship(lazy=first, init=False)

    class Second(Own):
        __tablename__ = "second"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        first_id: Mapped[int] = mapped_column(sa.ForeignKey("first.id"))
        thirds: Mapped[list[Third]] = relationship(lazy=second, init=False)

    class Third(Own):
        __tablename__ = "third"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        second_id: Mapped[int] = mapped_column(sa.ForeignKey("second.id"))
        rows: Mapped[list[Row]] = relationship(lazy="selectin", init=False)

    class Row(orm.TenantOwned, Own):
        __tablename__ = "rows"
        __tenant_column__ = "owner"
        id: Mapped[int] = mapped_column(primary_key=True, init=False)
        owner: Mapped[int]
        third_id: Mapped[int] = mapped_column(sa.ForeignKey("third.id"))

        @classmethod
        def current_tenant(cls) -> int:
            raise orm.TenantError("Nobody was chosen.")

    async with panel("sqlite+aiosqlite:///:memory:", open_to_all(First)) as client:
        await _create_tables(First, Second, Third, Row)
        await _add(First(name="a"))
        await _add(Second(first_id=1))
        await _add(Third(second_id=1))
        await _add(Row(owner=1, third_id=1))
        (await client.get("/admin/data/first/edit/1")).assert_ok()


async def test_an_event_keeps_what_only_leads_to_tenants(database: str) -> None:
    async with panel(database, open_to_all(Post)) as client:
        await _create_tables(Author, Membership, Post)
        await _add(Author(name="Ann"))
        await _add(Post(title="a", author_id=1))
        with in_company(1):
            async with db.session() as session:
                session.add(Membership(author_id=1))
        sent = await client.post("/admin/data/posts/edit/1", data={"title": "b"})
        sent.assert_status(303)
        assert [post.title for post in await rows_of(Post)] == ["b by Ann"]


async def test_deleting_a_shared_record_can_load_rows_of_tenants(database: str) -> None:
    async with panel(database, open_to_all(Street)) as client:
        await _create_tables(Street, House, Lodger)
        await _add(Street(name="Main"))
        await _add(House(street_id=1))
        (await client.get("/admin/data/streets/delete/1")).assert_ok()
        (await client.post("/admin/data/streets/delete/1")).assert_status(303)
        assert [house.street_id for house in await rows_of(House)] == [None]


async def test_what_the_events_of_shared_records_see(database: str) -> None:
    async with panel(database, open_to_all(Badge), open_to_all(Sign)) as client:
        await _create_tables(Badge, Sign)
        _seen.clear()
        with in_company(1):  # there is one invoice for each of two companies
            for name in ("badges", "signs"):
                sent = await client.post(f"/admin/data/{name}/new", data={"name": "a"})
                sent.assert_status(303)
            data = {"name": "b", "customer_id": "1"}
            (await client.post("/admin/data/badges/edit/1", data=data)).assert_status(303)
            (await client.post("/admin/data/badges/delete/1")).assert_status(303)
            (await client.post("/admin/data/badges/restore/1")).assert_status(303)
            (await client.post("/admin/data/signs/delete/1")).assert_status(303)
        assert _seen == [
            ("create", 1),
            ("create", 1),
            ("update", 1),
            ("delete", 1),  # which only sets a date
            ("restore", 1),
            ("delete", 2),
        ]


async def test_in_tenant_takes_what_a_field_takes(database: str) -> None:
    asked: list[Any] = []

    async def is_new(value: Any) -> bool:
        asked.append(value)
        return value != "old"

    rules = (
        field("name", in_tenant(lambda key: lambda _value, ctx: key == 1 or ctx.label)),
        field("name", in_tenant(lambda _key: is_new)),
    )
    async with panel(database, open_to_all(Draft, rules=rules)) as client:
        for company, name, status in (("1", "a", 303), ("2", "a", 422), ("1", "old", 422)):
            data = {"name": name, "company_id": company}
            (await client.post("/admin/data/drafts/new", data=data)).assert_status(status)
    assert asked == ["a", "a", "old"]


def test_an_upload_cannot_know_the_tenant() -> None:
    rule: Any = in_tenant(lambda _key: Email())
    with pytest.raises(ValueError, match=r"Upload of Product\.name can't have in_tenant"):
        sections_of([open_to_all(Product, uploads={Product.name: Upload(rule=rule)})])
