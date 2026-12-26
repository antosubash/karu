"""``orm.TenantOwned``: the rows of one tenant never reach another."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable, Generator
from contextvars import ContextVar
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.declarative import ConcreteBase
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    aliased,
    column_property,
    join,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
    with_polymorphic,
)
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import Grouping

from karu import App, Options, orm
from karu._internal.json import SecretStr
from karu._internal.scope import create_background_context, snapshot_for_finish
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.schema import Blueprint, Schema
from karu.testing.contracts import contract_tenant_owned
from karu.validation import Exists, Unique, ValidationError, field, validate

_company: ContextVar[str | None] = ContextVar("company", default=None)


@contextlib.contextmanager
def company(name: str | None) -> Generator[None]:
    token = _company.set(name)
    try:
        yield
    finally:
        _company.reset(token)


class Base(orm.Model, DeclarativeBase):
    pass


class CompanyOwned(orm.TenantOwned, kw_only=True, eq=False, repr=False):
    __tenant_column__ = "company_id"

    company_id: Mapped[str] = mapped_column("company", sa.String(26), init=False)

    @classmethod
    def current_tenant(cls) -> str:
        if (current := _company.get()) is None:
            raise orm.TenantError("No company was chosen.")
        return current


class Owner(Base):
    """A shared row, which the rows of several companies refer to."""

    __tablename__ = "tenant_owners"

    id: Mapped[int] = mapped_column(primary_key=True)
    projects: Mapped[list[Project]] = relationship(
        init=False, back_populates="owner", cascade="all, delete"
    )


class Project(CompanyOwned, Base):
    __tablename__ = "tenant_projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    owner_id: Mapped[int] = mapped_column(sa.ForeignKey("tenant_owners.id"), default=1)
    owner: Mapped[Owner] = relationship(init=False, back_populates="projects")


class Note(Base):
    """A shared row that refers to one of a company."""

    __tablename__ = "tenant_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(sa.ForeignKey("tenant_projects.id"))
    project: Mapped[Project | None] = relationship(init=False)
    owners: Mapped[list[Owner]] = relationship(
        init=False, viewonly=True, secondary="tenant_projects"
    )


class Counted(Base):
    __tablename__ = "tenant_counted"

    id: Mapped[int] = mapped_column(primary_key=True)
    projects: Mapped[int] = column_property(select(func.count(Project.id)).scalar_subquery())


class Miscounted(Base):
    __tablename__ = "tenant_miscounted"

    id: Mapped[int] = mapped_column(primary_key=True)
    projects: Mapped[int] = column_property(
        select(func.count().filter(Project.id > 0)).scalar_subquery()
    )


class Document(CompanyOwned, Base):
    __tablename__ = "tenant_documents"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "document"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(init=False)


class Contract(Document):
    """A child with a table of its own, which has no column for the company."""

    __tablename__ = "tenant_contracts"
    __mapper_args__ = {"polymorphic_identity": "contract"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(sa.ForeignKey("tenant_documents.id"), primary_key=True)
    amount: Mapped[int] = mapped_column(default=0)


class Draft(CompanyOwned, orm.SoftDeletes, Base):
    __tablename__ = "tenant_drafts"

    id: Mapped[int] = mapped_column(primary_key=True)
    seen: ClassVar[str | None] = None

    def before_create(self) -> None:
        type(self).seen = self.company_id


class Broken(CompanyOwned, Base):
    __tablename__ = "tenant_broken"
    id: Mapped[int] = mapped_column(primary_key=True)

    @classmethod
    def current_tenant(cls) -> Any:
        return None


Raw: Any = Project.__table__
Again: Any = Raw.alias("again")
Other = aliased(Project)


def _owners(t: Blueprint) -> None:
    t.id()


def _projects(t: Blueprint) -> None:
    t.id()
    t.string("company")
    t.string("name")
    t.big_integer("owner_id")


def _notes(t: Blueprint) -> None:
    t.id()
    t.big_integer("project_id")


def _drafts(t: Blueprint) -> None:
    t.id()
    t.string("company")
    t.soft_deletes_tz()


def _documents(t: Blueprint) -> None:
    t.id()
    t.string("company")
    t.string("kind")


def _contracts(t: Blueprint) -> None:
    t.id()
    t.big_integer("amount")


@pytest.fixture
async def db(db_url: str) -> AsyncIterator[DB]:
    """Company ``a`` has project 1 and ``b`` project 2, each with a note and the same owner."""
    found = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        schema = Schema(found)
        await schema.create("tenant_owners", _owners)
        await schema.create("tenant_projects", _projects)
        await schema.create("tenant_notes", _notes)
        await schema.create("tenant_drafts", _drafts)
        await schema.create("tenant_documents", _documents)
        await schema.create("tenant_contracts", _contracts)
        await schema.create("tenant_counted", _owners)
        await schema.create("tenant_miscounted", _owners)
        async with found.session() as session:
            session.add(Owner(id=1))
            for model in (Counted, Miscounted):
                await session.execute(sa.insert(model).values(id=1))
        for number, name in enumerate(("a", "b"), 1):
            with company(name):
                async with found.session() as session:
                    session.add(Project(id=number, name=f"of {name}"))
                    session.add(Draft(id=number))
                    session.add(Contract(id=number))
                async with found.session() as session:
                    session.add(Note(id=number, project_id=number))
        yield found
    finally:
        await found.close()


async def names(db: DB) -> list[tuple[int, str, str]]:
    rows = await db.table("tenant_projects").order_by("id").get()
    return [(row["id"], row["company"], row["name"]) for row in rows]


class _Anything(sa.ColumnElement[bool]):
    type = sa.Boolean()
    inherit_cache = True


class _AnyComparison(sa.BinaryExpression[bool]):
    inherit_cache = True


class _AnyNegation(sa.UnaryExpression[bool]):
    inherit_cache = True


class _AnyGrouping(Grouping[bool]):
    inherit_cache = True


@compiles(_Anything)
@compiles(_AnyComparison)
@compiles(_AnyNegation)
@compiles(_AnyGrouping)
def _write_anything(element: Any, compiler: Any, **kw: Any) -> str:
    return "1=1 OR 1=2"


LIMITED: dict[str, Callable[[], Any]] = {
    "model": lambda: select(Project.id).order_by(Project.name),
    "alias": lambda: select(Other.id),
    "only in a condition": lambda: select(func.max(Project.id)).where(Project.name != ""),
    "implicit join": lambda: select(Note.id).where(Note.project_id == Project.id),
    "join": lambda: select(Note.id).join(Project, Note.project_id == Project.id),
    "join of a relation": lambda: select(Note.id).join(Note.project),
    "join of an alias": lambda: select(Note.id).join(Other, Other.id == Note.project_id),
    "has": lambda: select(Note.id).where(Note.project.has()),
    "exists": lambda: select(Note.id).where(sa.exists().where(Project.id == Note.project_id)),
    "in": lambda: select(Note.id).where(Note.project_id.in_(select(Project.id))),
    "subquery": lambda: select(select(Project.id).subquery().c.id),
    "cte": lambda: select(select(Project.id).cte().c.id),
    "union": lambda: sa.union(select(Project.id), select(Other.id)),
    "scalar subquery": lambda: select(select(Project.id).scalar_subquery()),
    "column of the table beside the model": lambda: select(Project.id).where(Raw.c.id > 0),
    "child": lambda: select(Contract.id),
    "column of a child": lambda: select(Contract.amount + Contract.id),
    "alias of a child": lambda: select(aliased(Contract).id),
    "child through its parent": lambda: select(with_polymorphic(Document, [Contract]).id),
    "window beside a column": lambda: select(Project.id, func.count().over()),
    "text": lambda: select(Project.id).where(sa.text("1=1 OR 1=2")),
    "text after a condition": lambda: select(Project.id).where(
        Project.id > 0, sa.text("1=1 OR 1=2")
    ),
    "text in and_()": lambda: select(Project.id).where(
        sa.and_(sa.text("1=1 OR 1=2"), Project.id > 0)
    ),
    "text with a comment": lambda: select(Project.id).where(sa.text("1=1 -- everything")),
    "text in a comparison": lambda: select(Project.id).where(
        Project.id == sa.text("0 OR 1=1 OR 1=2")
    ),
    "literal column": lambda: select(Project.id).where(sa.literal_column("1=1 OR 1=2")),
    "custom operator": lambda: select(Project.id).where(
        Project.id.op("> 0 OR 1 =", precedence=20)(1)
    ),
    "custom operator before a column": lambda: select(Project.id).where(
        sa.UnaryExpression(Project.id > 0, modifier=operators.custom_op("OR 1 = 1"))
    ),
    "element with its own SQL": lambda: select(Project.id).where(_Anything()),
    "comparison with its own SQL": lambda: select(Project.id).where(
        _AnyComparison(Project.__table__.c.id, sa.literal(0), operators.gt)
    ),
    "negation with its own SQL": lambda: select(Project.id).where(
        _AnyNegation(Project.id > 0, operator=operators.inv)
    ),
    "brackets with their own SQL": lambda: select(Project.id).where(_AnyGrouping(Project.id > 0)),
    "empty text": lambda: select(Project.id).where(sa.text("")),
    "empty text in and_()": lambda: select(Project.id).where(sa.and_(Project.id > 0, sa.text(" "))),
    "text in a join": lambda: (
        select(Project.id).select_from(Owner).join(Project, sa.text("1=1 OR 1=2"))
    ),
    "text in a subquery": lambda: select(
        select(Project.id).where(sa.text("1=1 OR 1=2")).subquery().c.id
    ),
}


@pytest.mark.parametrize("name", LIMITED)
async def test_a_query_finds_only_the_rows_of_the_current_tenant(db: DB, name: str) -> None:
    for current, number in (("a", 1), ("b", 2), ("a", 1)):  # the second time from the cache
        with company(current):
            async with db.session(read_only=True) as session:
                assert (await session.execute(LIMITED[name]())).scalars().all() == [number]
    with pytest.raises(orm.TenantError, match="No company"):
        async with db.session(read_only=True) as session:
            await session.execute(LIMITED[name]())


async def test_relations_load_only_the_rows_of_the_current_tenant(db: DB) -> None:
    for load in (selectinload, joinedload):
        with company("b"):
            async with db.session(read_only=True) as session:
                owners = await session.scalars(select(Owner).options(load(Owner.projects)))
                assert [p.id for p in owners.unique().one().projects] == [2]
                notes = await session.scalars(
                    select(Note).options(load(Note.project)).order_by(Note.id)
                )
                assert [note.project and note.project.id for note in notes] == [None, 2]


async def test_raw_sql_cannot_undo_the_filter_of_a_change(db: DB) -> None:
    anything = sa.text("1=1 OR 1=2")
    with company("a"):
        async with db.session() as session:
            await session.execute(sa.update(Project).where(anything).values(name="new"))
        assert await names(db) == [(1, "a", "new"), (2, "b", "of b")]
        async with db.session() as session:
            await session.execute(sa.delete(Project).where(anything))
    assert await names(db) == [(2, "b", "of b")]


async def test_a_model_without_a_tenant_needs_none(db: DB) -> None:
    async with db.session() as session:
        assert (await session.scalars(select(Owner.id))).all() == [1]
        session.add(Owner(id=2))


REFUSED: dict[str, Callable[[], Any]] = {
    "only a window": lambda: select(func.max(Project.id).over()),
    "only a filter": lambda: select(func.count().filter(Project.id > 0)),
    "the table": lambda: select(Raw.c.id),
    "the table as FROM": lambda: select(func.count()).select_from(Raw),
    "a join of the table": lambda: select(Note.id).join(Raw, Raw.c.id == Note.project_id),
    "nested": lambda: select(Note.id, select(func.max(Project.id).over()).scalar_subquery()),
    "update from": lambda: (
        sa.update(Note).values(project_id=9).where(Note.project_id == Project.id)
    ),
    "update from an alias": lambda: (
        sa.update(Note).values(project_id=9).where(Note.project_id == Other.id)
    ),
    "a join() of models": lambda: select(Note.id).select_from(
        join(Note, Project, Note.project_id == Project.id)
    ),
    "a copy into a table": lambda: select(Project.id).into("copied"),
    "a secondary table": lambda: select(Note.id).join(Note.owners),
    "an alias of the table beside the model": lambda: select(Project.id).join(
        Again, Again.c.id == Project.id
    ),
    "the table of a child": lambda: select(sa.literal(1)).select_from(Contract.__table__),
    "update of a child": lambda: sa.update(Contract).values(amount=9),
    "delete of a child": lambda: sa.delete(Contract).where(Contract.id == 2),
    "insert": lambda: sa.insert(Project).values(id=9, company_id="b", name="x", owner_id=1),
    "insert from select": lambda: (
        sa.insert(Note)
        .from_select(["id", "project_id"], select(Project.id + 9, Project.id))
        .execution_options(with_trashed=True)
    ),
    "an alias and the table": lambda: select(Other.id).where(Raw.c.id == Other.id),
    "update of an alias": lambda: sa.update(Other).where(Raw.c.id == Other.id).values(name="x"),
    "move": lambda: sa.update(Project).values(company_id="b"),
    "move by column": lambda: sa.update(Project).values({Project.company_id: "b"}),
    "move in order": lambda: sa.update(Project).ordered_values((Project.company_id, "b")),
}


@pytest.mark.parametrize("name", REFUSED)
async def test_a_statement_that_cannot_be_limited_is_refused(db: DB, name: str) -> None:
    before = await names(db)
    with company("a"), pytest.raises(orm.TenantError):
        async with db.session() as session:
            await session.execute(REFUSED[name]())
    assert await names(db) == before
    assert await db.table("tenant_notes").count() == 2


async def test_parameters_cannot_move_rows_either(db: DB) -> None:
    for params in ({"company_id": "b"}, [{"id": 2, "name": "taken"}]):
        with company("a"), pytest.raises(orm.TenantError):
            async with db.session() as session:
                await session.execute(sa.update(Project), params)
    moved = sa.update(Project).values(company_id="b").returning(Project.id).cte()
    if db.dialect.name == "postgresql":
        with company("a"), pytest.raises(orm.TenantError, match="would move"):
            async with db.session() as session:
                await session.execute(select(moved.c.id))
    assert await names(db) == [(1, "a", "of a"), (2, "b", "of b")]


async def test_bulk_changes_stay_in_the_current_tenant(db: DB) -> None:
    with company("a"):
        async with db.session() as session:
            await session.execute(sa.update(Project).values(name="new"))
        assert await names(db) == [(1, "a", "new"), (2, "b", "of b")]
        async with db.session() as session:
            await session.execute(sa.delete(Project))
    assert await names(db) == [(2, "b", "of b")]


async def test_bulk_changes_reach_the_objects_of_the_session(db: DB) -> None:
    with company("a"):
        async with db.session() as session:
            project = await session.get_one(Project, 1)
            await session.execute(sa.update(Project).values(name="new"))
            assert project.name == "new"
            await session.execute(sa.delete(Project))
            assert project not in session


async def test_delete_using_is_refused(db: DB) -> None:
    statement = sa.delete(Note).where(Note.project_id == Project.id)
    # SQLAlchemy itself refuses it for SQLite.
    error = NotImplementedError if db.dialect.name == "sqlite" else orm.TenantError
    with company("a"), pytest.raises(error):
        async with db.session() as session:
            await session.execute(statement.execution_options(synchronize_session=False))


async def test_a_delete_in_a_cte_stays_in_the_current_tenant(db: DB) -> None:
    deleted = select(sa.delete(Project).returning(Project.id).cte().c.id)
    if db.dialect.name == "sqlite":
        pytest.skip("SQLite has no DELETE in a WITH.")
    with company("a"):
        async with db.session() as session:
            assert (await session.scalars(deleted)).all() == [1]
    assert await names(db) == [(2, "b", "of b")]


async def test_bulk_methods_are_refused(db: DB) -> None:
    attempts: list[Callable[[Any], None]] = [
        lambda s: s.bulk_update_mappings(Project, [{"id": 2, "name": "taken"}]),
        lambda s: s.bulk_insert_mappings(Project, [{"id": 3, "name": "x", "company_id": "b"}]),
        lambda s: s.bulk_save_objects([Project(id=3, name="x")]),
    ]
    for attempt in attempts:
        with company("a"), pytest.raises(orm.TenantError, match="bulk methods"):
            async with db.session() as session:
                await session.run_sync(attempt)
    async with db.session() as session:
        await session.run_sync(lambda s: s.bulk_save_objects([Owner(id=2)]))
    assert await names(db) == [(1, "a", "of a"), (2, "b", "of b")]


async def test_a_column_property_counts_only_the_rows_of_the_current_tenant(db: DB) -> None:
    with company("a"):
        async with db.session(read_only=True) as session:
            counted = await session.get_one(Counted, 1)
            assert counted.projects == 1
            await session.refresh(counted)
            assert counted.projects == 1
            with pytest.raises(orm.TenantError):
                await session.get(Miscounted, 1)
    with pytest.raises(orm.TenantError):
        async with db.session(read_only=True) as session:
            await session.get(Counted, 1)


async def test_refresh_reads_an_object_again(db: DB) -> None:
    with company("a"):
        async with db.session() as session:
            session.add(contract := Contract(id=5))
            await session.flush()
            await session.refresh(contract)
            session.expire(contract)
            await session.refresh(contract, ["amount"])
            assert contract.amount == 0
        with company("b"), pytest.raises(orm.TenantError, match="another tenant"):
            async with db.session() as session:
                with orm.all_tenants():
                    foreign = await session.get_one(Contract, 5)
                await session.refresh(foreign)


async def test_a_relation_does_not_find_a_row_that_the_session_has_already(db: DB) -> None:
    async with db.session(read_only=True) as session:
        with orm.all_tenants():
            held = (await session.scalars(select(Project))).all()
        with company("a"):
            note = await session.get_one(Note, 2)
            await session.refresh(note, ["project"])
            assert note.project is None
        with orm.all_tenants():  # also for an object that was loaded before
            await session.refresh(note, ["project"])
            assert note.project in held


async def test_a_statement_on_the_connection_is_checked_too(db: DB) -> None:
    with company("a"):
        async with db.session(read_only=True) as session:
            connection = await session.connection()
            with pytest.raises(orm.TenantError):
                await connection.execute(select(Project.id))


def test_a_mapping_that_cannot_be_limited_is_refused() -> None:
    class Apart(orm.Model, DeclarativeBase):
        """A registry of its own: the class that is refused stays half mapped in it."""

    class Shared(Apart):
        __tablename__ = "shared"

        id: Mapped[int] = mapped_column(primary_key=True)

    with pytest.raises(orm.TenantError, match="also finds the rows of Secret"):

        class Secret(CompanyOwned, Shared):
            """It would be in the table of its parent, whose queries have no filter."""


def test_a_tenants_table_cannot_be_the_secondary_table_of_a_writable_relation() -> None:
    class Separate(orm.Model, DeclarativeBase):
        pass

    class Label(Separate):
        __tablename__ = "labels"

        id: Mapped[int] = mapped_column(primary_key=True)

    class Link(CompanyOwned, Separate):
        __tablename__ = "links"

        page_id: Mapped[int] = mapped_column(sa.ForeignKey("pages.id"), primary_key=True)
        label_id: Mapped[int] = mapped_column(sa.ForeignKey("labels.id"), primary_key=True)

    class Page(Separate):
        __tablename__ = "pages"

        id: Mapped[int] = mapped_column(primary_key=True)
        labels: Mapped[list[Label]] = relationship(Label, init=False, secondary="links")

    with pytest.raises(orm.TenantError, match="Make a relation to Link"):
        Separate.registry.configure()


async def test_a_list_of_new_rows_is_refused(db: DB) -> None:
    rows = [{"id": 3, "name": "x", "company_id": "b", "owner_id": 1}]
    for target in (Project, Raw):
        with company("a"), pytest.raises(orm.TenantError):
            async with db.session() as session:
                await session.execute(sa.insert(target), rows)


async def test_a_full_join_is_refused(db: DB) -> None:
    for statement in (
        select(Owner.id, Project.name).join(Owner.projects, full=True),
        select(Note.id, Project.name).join(Project, Note.project_id == Project.id, full=True),
    ):
        with company("a"), pytest.raises(orm.TenantError):
            async with db.session(read_only=True) as session:
                await session.execute(statement)


async def test_the_table_of_a_child_must_be_joined_to_its_parent(db: DB) -> None:
    table: Any = Contract.__table__
    joined = select(Document.id, table.c.id).join(table, Document.id == table.c.id)
    others = select(Note.id, table.c.id).select_from(Document)
    others = others.join(Note, Note.id == Document.id).join(table, table.c.id != Note.id)
    with company("a"):
        async with db.session(read_only=True) as session:
            assert (await session.execute(joined)).all() == [(1, 1)]
        with pytest.raises(orm.TenantError, match="reads Contract"):
            async with db.session(read_only=True) as session:
                await session.execute(others)


async def test_a_value_that_a_flush_reads_is_checked(db: DB) -> None:
    """These statements don't go through the session, so nothing adds the condition."""

    async def change(session: Any) -> None:
        (await session.get_one(Project, 1)).owner_id = highest

    async def change_shared(session: Any) -> None:
        (await session.get_one(Note, 1)).project_id = highest

    async def add(session: Any) -> None:
        session.add(Project(id=3, name="x", owner_id=highest))

    highest: Any = select(func.max(Project.id)).scalar_subquery()
    for attempt in (change, change_shared, add):
        with company("a"), pytest.raises(orm.TenantError, match="reads Project"):
            async with db.session() as session:
                await attempt(session)


async def test_changes_on_the_connection_are_refused(db: DB) -> None:
    before = await names(db)
    for statement in (sa.update(Raw).values(name="x"), sa.delete(Raw), sa.update(Project)):
        with company("a"), pytest.raises(orm.TenantError):
            async with db.session() as session:
                connection = await session.connection()
                await connection.execute(statement.where(Raw.c.id > 0), {})
    assert await names(db) == before


async def test_a_condition_outside_of_a_subquery_must_limit_all_of_it(db: DB) -> None:
    again = Raw.alias("again")
    for inside in (
        select(Raw, again.c.name.label("other")).where(Raw.c.id != again.c.id),
        select(Raw, func.lag(Raw.c.name).over(order_by=Raw.c.id).label("other")),
        select(Raw).limit(1),
        select(Raw).fetch(1),
        select(Raw).except_(select(Raw).where(Raw.c.id == 1)),
    ):
        rows = inside.subquery()
        with company("a"), pytest.raises(orm.TenantError):
            async with db.session(read_only=True) as session:
                await session.execute(select(aliased(Project, rows)))


async def test_a_query_for_nothing_is_allowed(db: DB) -> None:
    with company("a"):
        async with db.session() as session:
            assert (await session.scalars(select(Project).where(sa.false()))).all() == []
            await session.execute(sa.update(Project).where(sa.false()).values(name="x"))
            await session.execute(sa.delete(Project).filter(sa.false()))
        with pytest.raises(orm.TenantError):
            async with db.session() as session:  # each part is checked by itself
                nothing = select(Project.id).where(sa.false())
                await session.execute(select(nothing.exists(), func.count(Raw.c.id)))
    assert await names(db) == [(1, "a", "of a"), (2, "b", "of b")]


class Loaded(CompanyOwned, Base):
    """A parent whose queries also load the columns of its children."""

    __tablename__ = "tenant_loaded"
    __mapper_args__ = {"polymorphic_on": "kind", "with_polymorphic": "*"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(init=False)


class LoadedChild(Loaded):
    __tablename__ = "tenant_loaded_children"
    __mapper_args__ = {"polymorphic_identity": "child"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(sa.ForeignKey("tenant_loaded.id"), primary_key=True)
    amount: Mapped[int] = mapped_column(default=0)


class Animal(ConcreteBase, CompanyOwned, Base):
    __tablename__ = "tenant_animals"
    __mapper_args__ = {"polymorphic_identity": "animal", "concrete": True}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True)


class Cat(Animal):
    __tablename__ = "tenant_cats"
    __mapper_args__ = {"polymorphic_identity": "cat", "concrete": True}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column("company", sa.String(26), init=False)


async def test_works_with_the_other_kinds_of_inheritance(db: DB) -> None:
    schema = Schema(db)
    await schema.create("tenant_loaded", _documents)
    await schema.create("tenant_loaded_children", _contracts)
    await schema.create("tenant_animals", _drafts)
    await schema.create("tenant_cats", _drafts)
    for number, name in enumerate(("a", "b"), 1):
        with company(name):
            async with db.session() as session:
                session.add_all([LoadedChild(id=number), Animal(id=number), Cat(id=number)])
    with company("a"):
        async with db.session() as session:
            child = await session.get_one(Loaded, 1)
            await session.refresh(child)
            session.expire(child)
            await session.refresh(child, ["amount"])
            assert (await session.scalars(select(Loaded.id))).all() == [1]
            animals = (await session.scalars(select(Animal))).all()
            assert sorted((type(row).__name__, row.id) for row in animals) == [
                ("Animal", 1),
                ("Cat", 1),
            ]
            assert (await session.scalars(select(Cat.id))).all() == [1]


async def test_a_new_row_gets_the_current_tenant_before_its_listeners(db: DB) -> None:
    with company("b"):
        async with db.session() as session:
            session.add(draft := Draft(id=3))
            session.add(Project(id=3, name="new"))
    assert draft.seen == "b"
    assert (await names(db))[2] == (3, "b", "new")
    with pytest.raises(orm.TenantError, match="No company"):
        async with db.session() as session:
            session.add(Project(id=4, name="lost"))


async def test_rows_of_another_tenant_cannot_be_saved_or_deleted(db: DB) -> None:
    with orm.all_tenants():
        async with db.session() as session:
            foreign = await session.get_one(Project, 2)

    async def attempt(change: Callable[[Any], Any]) -> None:
        with company("a"), pytest.raises(orm.TenantError):
            async with db.session() as session:
                change(session)
                if foreign in session.deleted or foreign in session:
                    await session.flush()

    def new_elsewhere(session: Any) -> None:
        project = Project(id=5, name="planted")
        project.company_id = "b"
        session.add(project)

    def rename(session: Any) -> None:
        session.add(foreign)
        foreign.name = "changed"

    await attempt(new_elsewhere)
    await attempt(rename)
    with company("a"), pytest.raises(orm.TenantError, match="another tenant"):
        async with db.session() as session:
            await session.delete(foreign)
    with company("a"), pytest.raises(orm.TenantError, match="can't move"):
        async with db.session() as session:
            own = await session.get_one(Project, 1)
            own.company_id = "b"
    assert await names(db) == [(1, "a", "of a"), (2, "b", "of b")]


async def test_a_cascade_cannot_delete_rows_of_another_tenant(db: DB) -> None:
    with orm.all_tenants():
        async with db.session() as session:
            owner = await session.get_one(Owner, 1, options=[selectinload(Owner.projects)])
    with company("a"), pytest.raises(orm.TenantError, match="another tenant"):
        async with db.session() as session:
            await session.delete(owner)
    assert len(await names(db)) == 2


async def test_get_does_not_return_a_row_of_another_tenant(db: DB) -> None:
    async with db.session() as session:
        with company("a"):
            assert await session.get(Project, 2) is None
            assert await session.get(Project, 1) is not None
        with company("b"):  # the session still holds project 1
            assert await session.get(Project, 1) is None


async def test_all_tenants_reaches_every_row_and_ends_with_its_block(db: DB) -> None:
    with orm.all_tenants():
        async with db.session() as session:
            assert (await session.scalars(select(Project.id).order_by(Project.id))).all() == [1, 2]
            moved = await session.get_one(Project, 1)
            moved.company_id = "b"
    assert [row[1] for row in await names(db)] == ["b", "b"]
    with pytest.raises(orm.TenantError):
        async with db.session(read_only=True) as session:
            await session.scalars(select(Project))


async def test_other_work_does_not_inherit_all_tenants() -> None:
    app = App(Options())
    async with app, app.scope() as unit:
        with orm.all_tenants():
            from karu._internal.scope import ignores_tenants

            assert ignores_tenants()
            assert not create_background_context(unit).run(ignores_tenants)
            assert not snapshot_for_finish().run(ignores_tenants)
            async with app.scope():
                assert not ignores_tenants()
            assert ignores_tenants()


async def test_works_together_with_soft_deletes(db: DB) -> None:
    with company("a"):
        async with db.session() as session:
            await session.delete(await session.get_one(Draft, 1))
        async with db.session() as session:
            assert (await session.scalars(select(Draft.id))).all() == []
            assert (
                await session.scalars(select(Draft.id).where(sa.text("1=1 OR 1=2")))
            ).all() == []
            everything = select(Draft.id).execution_options(with_trashed=True)
            assert (await session.scalars(everything)).all() == [1]


async def test_a_tenant_that_is_none_is_an_error(db: DB) -> None:
    with pytest.raises(orm.TenantError, match="returned None"):
        async with db.session() as session:
            session.add(Broken(id=1))


async def test_contract_tenant_owned(db: DB) -> None:
    ids = iter(range(10, 20))

    def make() -> Project:
        return Project(id=next(ids), name="contract")

    await contract_tenant_owned(db, make, company, ("a", "b"))
    with pytest.raises(AssertionError, match="gets the tenant"):
        await contract_tenant_owned(db, make, lambda _: company("a"), ("a", "b"))


class Form(BaseModel):
    name: str = "x"
    project_id: int = 0


class AnyForm(BaseModel):
    project_id: Any = 0


async def test_form_rules_look_only_at_the_current_tenant(db: DB) -> None:
    exists, unique = field("project_id", Exists(Project, "id")), field("name", Unique(Project))
    with company("a"):
        await validate(Form, {"project_id": 1}, exists, db=db)
        await validate(Form, {"name": "of b"}, unique, db=db)
        for unknown in (2, "abc"):
            with pytest.raises(ValidationError):
                await validate(AnyForm, {"project_id": unknown}, exists, db=db)
        with pytest.raises(ValidationError):
            await validate(Form, {"name": "of a"}, unique, db=db)
    with orm.all_tenants():
        await validate(Form, {"project_id": 2}, exists, db=db)
    with pytest.raises(orm.TenantError):
        await validate(Form, {"project_id": 1}, exists, db=db)
