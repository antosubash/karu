"""Search indexes of SQLAlchemy models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, load_only, mapped_column, relationship

from karu import App, Options, SecretStr, orm
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.migrate import Migration
from karu.orm._records import find_by_key
from karu.queue import MemoryDriver, Worker
from karu.schema import Schema
from karu.search import MemorySearchEngine
from karu.testing import CommandTester


class Base(orm.Model, DeclarativeBase):
    pass


class Writer(Base):
    __tablename__ = "found_writers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


class Note(orm.Uuid7Key, orm.SoftDeletes, Base):
    __tablename__ = "found_notes"
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "note"}  # noqa: RUF012

    kind: Mapped[str] = mapped_column(init=False)
    title: Mapped[str]
    pin: Mapped[str] = mapped_column("pin_code", info=orm.HIDDEN, default="1234")
    key: Mapped[str | None] = mapped_column(orm.EncryptedText, default=None)
    writer_id: Mapped[int] = mapped_column(sa.ForeignKey("found_writers.id"), default=1)
    body: Mapped[str] = mapped_column(deferred=True, default="text")
    writer: Mapped[Writer] = relationship(init=False, lazy="selectin")

    @classmethod
    def searchable_as(cls) -> str:
        return "notes"

    def search_key(self) -> str:
        return f"note-{self.id}"

    def to_searchable_array(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "writer": self.writer.name,
            "body": self.body,
            "pin": self.pin,
            "pin_code": self.pin,
            "key": self.key,
        }


class Memo(Note):
    __mapper_args__ = {"polymorphic_identity": "memo"}  # noqa: RUF012

    @classmethod
    def searchable_as(cls) -> str:
        return "memos"

    def to_searchable_array(self) -> dict[str, Any]:
        return {"title": "from the subclass"}


class Side(Enum):
    LEFT = 1
    RIGHT = 2


class Line(Base):
    __tablename__ = "found_lines"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["book", "day", "side"], ["found_pages.book", "found_pages.day", "found_pages.side"]
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    book: Mapped[UUID]
    day: Mapped[date]
    side: Mapped[Side] = mapped_column(sa.Enum(Side, native_enum=False), default=Side.LEFT)


class Page(Base):
    __tablename__ = "found_pages"

    book: Mapped[UUID] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True, info=orm.HIDDEN)
    side: Mapped[Side] = mapped_column(
        sa.Enum(Side, native_enum=False), primary_key=True, default=Side.LEFT
    )
    number: Mapped[int]
    lines: Mapped[list[Line]] = relationship(init=False, lazy="joined")

    @classmethod
    def searchable_as(cls) -> str:
        return "pages"

    def search_key(self) -> str:
        return f"{self.book}-{self.number}"

    def to_searchable_array(self) -> dict[str, Any]:
        return {"number": self.number}


async def _create_tables(schema: Schema) -> None:
    await schema.create("found_writers", lambda t: (t.id(), t.string("name")))
    await schema.create(
        "found_notes",
        lambda t: (
            t.uuid("id").primary(),
            t.string("kind"),
            t.string("title"),
            t.string("pin_code"),
            t.text("key").nullable(),
            t.big_integer("writer_id"),
            t.string("body"),
            t.timestamp_tz("deleted_at").nullable(),
        ),
    )
    await schema.create(
        "found_pages",
        lambda t: (
            t.uuid("book"),
            t.date("day"),
            t.string("side"),
            t.integer("number"),
            t.primary(["book", "day", "side"]),
        ),
    )
    await schema.create(
        "found_lines", lambda t: (t.id(), t.uuid("book"), t.date("day"), t.string("side"))
    )


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'notes.db'}"
    return request.getfixturevalue("pg_schema_url")


@pytest.fixture(params=["", "search"], ids=["direct", "queued"])
def queue(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
async def app(db_url: str, queue: str) -> AsyncIterator[App]:
    env = {"DB_URL": db_url, "QUEUE_DRIVER": "memory", "SEARCH_QUEUE": queue}
    app = App(
        Options(
            env=read_testing_env(env),
            searchable_models=(Note, Memo, Page),
            migrations=(Migration("0001_create_notes", up=_create_tables),),
            search_engine=MemorySearchEngine(),
            queue_connections={"memory": MemoryDriver()},
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            async with app.db.session() as s:
                s.add(Writer(id=1, name="Ann"))
            yield app
    finally:
        await app.close()


async def _found(app: App, model: Any = Note) -> dict[str, dict[str, Any]]:
    if app.config.search.queue:
        worker = Worker(app.queue, queues=("search",), stop_when_empty=True, log_jobs=False)
        await worker.run()
    hits = (await app.search.search(model, limit=100)).hits
    return {hit.id: {k: v for k, v in hit.document.items() if k != "id"} for hit in hits}


async def test_saving_a_model_updates_its_index_after_the_commit(app: App) -> None:
    async with app.db.session() as s:
        s.add(note := Note(title="One", key="secret"))
        await s.flush()
        assert await _found(app) == {}
        note.title = "Two"
    key = f"note-{note.id}"
    # Hidden and encrypted columns are left out, also under the column's own name.
    assert await _found(app) == {key: {"title": "Two", "writer": "Ann", "body": "text"}}

    with pytest.raises(LookupError):
        async with app.db.session() as s:
            s.add(note)
            note.title = "Undone"
            await s.flush()
            raise LookupError
    assert (await _found(app))[key]["title"] == "Two"


async def test_deleted_models_leave_the_index_until_they_are_restored(app: App) -> None:
    async with app.db.session() as s:
        s.add(note := Note(title="One"))
    async with app.db.session() as s:
        s.add(note)
        await s.delete(note)
    assert await _found(app) == {}
    async with app.db.session() as s:
        s.add(note)
        note.title = "Changed in the bin"
    assert await _found(app) == {}
    async with app.db.session() as s:
        s.add(note)
        note.deleted_at = None
    assert [doc["title"] for doc in (await _found(app)).values()] == ["Changed in the bin"]
    async with app.db.session() as s:
        s.add(note)
        await orm.force_delete(s, note)
    assert await _found(app) == {}


async def test_subclasses_and_composite_keys(app: App) -> None:
    book = UUID(int=5)
    async with app.db.session() as s:
        s.add(memo := Memo(title="Memo"))
        s.add_all([Page(book=book, day=date(2026, 1, 1 + n), number=n) for n in range(3)])
        s.add_all([Line(book=book, day=date(2026, 1, 1)) for _ in range(2)])
    assert [doc["title"] for doc in (await _found(app)).values()] == ["Memo"]
    async with app.db.session() as s:
        s.add(memo)
        memo.title = "Changed"
    assert [doc["title"] for doc in (await _found(app)).values()] == ["Changed"]
    assert [doc["title"] for doc in (await _found(app, Memo)).values()] == ["from the subclass"]
    async with app.db.session() as s:
        s.add(memo)
        await s.delete(memo)
    assert await _found(app) == await _found(app, Memo) == {}
    pages = {f"{book}-{n}": {"number": n} for n in range(3)}
    assert await _found(app, Page) == pages


async def test_a_loaders_subclass_is_imported_as_the_registered_class(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        Note, "all", staticmethod(lambda: [Memo(title="Memo", body="")]), raising=False
    )
    monkeypatch.setattr(Note, "to_searchable_array", lambda self: {"title": self.title})
    result = await CommandTester(app).run("search:import", "notes")
    assert result.exit_code == 0, result.output
    assert [doc["title"] for doc in (await _found(app)).values()] == ["Memo"]


async def test_a_column_that_is_not_loaded_does_not_undo_the_change(app: App) -> None:
    async with app.db.session() as s:
        s.add(Note(title="One"))
    async with app.db.session() as s:
        note = (await s.scalars(sa.select(Note).options(load_only(Note.title)))).one()
        note.title = "Two"
    assert [doc["title"] for doc in (await _found(app)).values()] == ["Two"]


async def test_import_reads_models_in_batches(app: App) -> None:
    async with app.db.session() as s:
        with orm.muted():
            notes = [Note(title=f"N{n}") for n in range(5)]
            s.add_all([*notes, Memo(title="Memo")])
            s.add_all(
                [Page(book=UUID(int=n % 2), day=date(2026, 1, 1 + n), number=n) for n in range(5)]
            )
            await s.flush()
            await s.delete(notes[0])
            await s.flush()
    assert await _found(app) == await _found(app, Page) == {}
    result = await CommandTester(app).run("search:import", "--chunk=2")
    assert result.exit_code == 0, result.output
    titles = {doc["title"] for doc in (await _found(app)).values()}
    assert titles == {"N1", "N2", "N3", "N4", "Memo"}
    assert len(await _found(app, Page)) == 5
    assert all(doc.keys() == {"title", "writer", "body"} for doc in (await _found(app)).values())


async def test_models_of_another_database_are_indexed_at_once(app: App, tmp_path: Path) -> None:
    other = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'other.db'}")))
    try:
        await _create_tables(Schema(other))
        async with other.session() as s:
            s.add_all([Writer(id=1, name="Bo"), note := Note(title="Elsewhere")])
        [hit] = (await app.search.search(Note)).hits
        assert hit.document["writer"] == "Bo"
        async with other.session() as s:
            s.add(note)
            await s.delete(note)
        assert (await app.search.search(Note)).hits == ()
    finally:
        await other.close()


async def test_keys_that_0_1_0_queued_are_still_found(tmp_path: Path) -> None:
    class Base(orm.Model, DeclarativeBase):
        pass

    class Numbered(Base):
        __tablename__ = "numbered"

        id: Mapped[int] = mapped_column(primary_key=True)

    class Keyed(orm.Uuid7Key, Base):
        __tablename__ = "keyed"

    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")))
    try:
        await Schema(db).create("numbered", lambda t: t.id())
        await Schema(db).create("keyed", lambda t: t.uuid().primary())
        async with db.session() as s:
            s.add(Numbered(id=7))
            s.add(keyed := Keyed())
        assert (await find_by_key(db, Numbered, 7)).id == 7
        for old in ({"uuid": str(keyed.id)}, str(keyed.id)):
            assert (await find_by_key(db, Keyed, old)).id == keyed.id
    finally:
        await db.close()
