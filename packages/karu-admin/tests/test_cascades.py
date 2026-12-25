"""The panel says what else goes when a record is deleted."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from karu_admin import AdminPackage, Resource, anyone, cascades


class Base(orm.Model, DeclarativeBase):
    """The models of the clinic."""


class Service(Base):
    __tablename__ = "services"

    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid4)
    name: Mapped[str] = mapped_column(default="Massage")


class Appointment(Base):
    """Goes with its service because the database says so, which the model doesn't."""

    __tablename__ = "appointments"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    service_id: Mapped[UUID] = mapped_column(sa.ForeignKey("services.id"))


class Page(Base):
    """A tree, whose parts go by the relationship and not by the database."""

    __tablename__ = "pages"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    parent_id: Mapped[int | None] = mapped_column(sa.ForeignKey("pages.id"), default=None)
    parts: Mapped[list[Page]] = relationship(cascade="all, delete-orphan", init=False)


def _services(t: Blueprint) -> None:
    t.uuid("id").primary()
    t.string("name")


def _appointments(t: Blueprint) -> None:
    t.id()
    t.uuid("service_id").constrained("services", on_delete="cascade")


def _reminders(t: Blueprint) -> None:
    t.id()
    t.foreign_id("appointment_id").constrained("appointments", on_delete="cascade")


def _pages(t: Blueprint) -> None:
    t.id()
    t.foreign_id("parent_id").nullable()


async def _desks(schema: Schema) -> None:
    def drawers(t: Blueprint) -> None:
        t.id()

    def desks(t: Blueprint) -> None:
        t.id()
        t.foreign_id("drawer_id").nullable()

    def stickies(t: Blueprint) -> None:
        t.id()
        t.foreign_id("desk_id").nullable().constrained("desks", on_delete="cascade")

    await schema.create("drawers", drawers)
    await schema.create("desks", desks)
    await schema.create("stickies", stickies)


def _boxes(t: Blueprint) -> None:
    t.id()


async def _create(schema: Schema) -> None:
    await schema.create("boxes", _boxes)
    await _desks(schema)
    await schema.create("services", _services)
    await schema.create("appointments", _appointments)
    await schema.create("reminders", _reminders)
    await schema.create("pages", _pages)


@asynccontextmanager
async def _panel(database: str, *resources: Resource[Any]) -> AsyncGenerator[Browser]:
    package = AdminPackage(resources=resources, can_enter=anyone)
    clinic = Migration(name="m2_clinic", up=_create)
    options = app_options(package, clinic, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        ada = await users.create(name="Ada", email="ada@example.com", password="x")
        client.acting_as(ada)
        with client.without_csrf():
            yield client


async def _booked(appointments: int) -> UUID:
    async with db.session() as session:
        session.add(service := Service())
        await session.flush()
        session.add_all(Appointment(service_id=service.id) for _ in range(appointments))
        await session.flush()
        await session.execute(
            sa.text("insert into reminders (appointment_id) select id from appointments")
        )
    return service.id


_SERVICES = Resource(Service, can_delete=anyone)
_APPOINTMENTS = Resource(Appointment, label="Visits")


async def test_the_databases_cascades_are_counted(database: str) -> None:
    async with _panel(database, _SERVICES, _APPOINTMENTS) as client:
        service = await _booked(2)
        page = await client.get(f"/admin/data/services/delete/{service}")
        page.assert_see_text("deleted along with it").assert_see_text("Visits: 2")
        page.assert_see_text("Reminders: 2")


async def test_nothing_is_said_when_nothing_else_goes(database: str) -> None:
    async with _panel(database, _SERVICES) as client:
        service = await _booked(0)
        page = await client.get(f"/admin/data/services/delete/{service}")
        page.assert_ok().assert_dont_see("deleted along with it")


async def test_a_large_number_is_not_counted_to_the_end(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cascades, "MOST", 2)
    monkeypatch.setattr("karu_admin.handlers.deletions.MOST", 2)
    async with _panel(database, _SERVICES) as client:
        service = await _booked(5)
        page = await client.get(f"/admin/data/services/delete/{service}")
        page.assert_see_text("Appointments: more than 2")


async def test_a_tree_counts_its_parts_and_not_itself(database: str) -> None:
    async with _panel(database, Resource(Page, can_delete=anyone)) as client:
        async with db.session() as session:
            session.add(Page())
            await session.flush()
            session.add(Page(parent_id=1))
            await session.flush()
            session.add(Page(parent_id=2))
        page = await client.get("/admin/data/pages/delete/1")
        page.assert_see_text("Pages: 2")
        (await client.get("/admin/data/pages/delete/3")).assert_dont_see("along with it")


class Desk(Base):
    """Leaves its notes behind: the relationship empties their key first."""

    __tablename__ = "desks"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    drawer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("drawers.id"), default=None)
    drawer: Mapped[Drawer | None] = relationship(
        cascade="all, delete-orphan", single_parent=True, init=False
    )
    notes: Mapped[list[Sticky]] = relationship(init=False)


class Drawer(Base):
    __tablename__ = "drawers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)


class Sticky(Base):
    __tablename__ = "stickies"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    desk_id: Mapped[int | None] = mapped_column(sa.ForeignKey("desks.id"), default=None)


async def test_it_says_what_the_relationships_really_do(database: str) -> None:
    async with _panel(database, Resource(Desk, can_delete=anyone)) as client:
        async with db.session() as session:
            session.add(drawer := Drawer())
            await session.flush()
            session.add(desk := Desk(drawer_id=drawer.id))
            await session.flush()
            session.add(Sticky(desk_id=desk.id))
            # Without a key of its own, and with the cascade on the column, as SQL by hand has it.
            ddl = "create table logs (desk_id bigint references desks (id) on delete cascade)"
            await session.execute(sa.text(ddl))
            await session.execute(sa.text("insert into logs (desk_id) values (1), (1)"))
        page = await client.get("/admin/data/desks/delete/1")
        page.assert_see_text("Drawers: 1").assert_see_text("Logs: 2")
        page.assert_dont_see("Stickies")


class Box(Base):
    """Cascades to many parts, one of which leads back to it."""

    __tablename__ = "boxes"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    parts: Mapped[list[Part]] = relationship(cascade="all", back_populates="box", init=False)


class Part(Base):
    """Is in a table that names no key."""

    __tablename__ = "parts"

    id: Mapped[int] = mapped_column(sa.Integer, nullable=False, init=False)
    box_id: Mapped[int] = mapped_column(sa.ForeignKey("boxes.id"), nullable=False)
    box: Mapped[Box] = relationship(cascade="all", back_populates="parts", init=False)
    __mapper_args__ = {"primary_key": [id]}  # noqa: RUF012


async def test_many_parts_that_lead_back_are_counted(database: str) -> None:
    async with _panel(database, Resource(Box, can_delete=anyone)) as client:
        async with db.session() as session:
            session.add(Box())
            await session.flush()
            await session.execute(sa.text("create table parts (id integer, box_id integer)"))
            rows = [{"id": n} for n in range(1200)]
            await session.execute(sa.text("insert into parts values (:id, 1)"), rows)
        page = await client.get("/admin/data/boxes/delete/1")
        page.assert_see_text("Parts: more than 1000").assert_dont_see("Boxes: ")
