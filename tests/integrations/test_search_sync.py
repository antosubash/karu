"""Keeping indexes in step with models: registration, automatic sync, and ``search:import``."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, ScopeError, SecretStr, StartupError, orm
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import DB, current, open_db
from karu.migrate import Migration
from karu.queue import MemoryDriver, Worker
from karu.schema import Schema
from karu.search import (
    MemorySearchEngine,
    SearchError,
    is_syncing_disabled,
    without_syncing_to_search,
)
from karu.search.types import extract_document
from karu.strings.ids import uuid7
from karu.testing import CommandTester, fake_search


class _Base(orm.Model, DeclarativeBase):
    pass


class _Note(_Base):
    __tablename__ = "notes"

    title: Mapped[str]
    id: Mapped[str] = mapped_column(primary_key=True, default_factory=lambda: str(uuid7()))

    @classmethod
    def searchable_as(cls) -> str:
        return "notes"

    def search_key(self) -> str:
        return f"note-{self.id}"

    def to_searchable_array(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title}


class _PinnedNote(_Note):
    """Lives in the table of ``_Note``, which is the registered class."""

    @classmethod
    def searchable_as(cls) -> str:
        return "pinned"

    def search_key(self) -> str:
        return f"pinned-{self.id}"

    def to_searchable_array(self) -> dict[str, Any]:
        return {"title": "From the subclass"}


class _Draft(_Note):
    __tablename__ = "drafts"
    __mapper_args__ = {"concrete": True}  # noqa: RUF012

    title: Mapped[str] = mapped_column()
    id: Mapped[str] = mapped_column(primary_key=True, default_factory=lambda: str(uuid7()))


async def _create_notes(schema: Schema) -> None:
    await schema.create("notes", lambda t: (t.string("id").primary(), t.string("title")))


class _BrokenEngine(MemorySearchEngine):
    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        raise SearchError("engine is down")


def _app(tmp_path: Path, *, search_queue: str = "", **options: Any) -> App:
    import dataclasses

    env = {"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'notes.db'}", **options.pop("env", {})}
    options.setdefault("search_engine", MemorySearchEngine())
    if search_queue:
        options["configure"] = lambda cfg, _: dataclasses.replace(
            cfg, search=dataclasses.replace(cfg.search, queue=search_queue)
        )
    return App(
        Options(
            env=read_testing_env(env),
            searchable_models=(_Note,),
            migrations=(Migration("0001_create_notes", up=_create_notes),),
            **options,
        )
    )


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[App]:
    app = _app(tmp_path)
    try:
        async with app.scope():
            await app.migrator().run()
            yield app
    finally:
        await app.close()


async def _insert[M](cls: type[M], title: str, db: DB | None = None) -> M:
    async with (db or current()).session() as s:
        s.add(row := cast(Any, cls)(title=title))
    return row


async def _delete(row: _Note, db: DB | None = None) -> None:
    async with (db or current()).session() as s:
        await s.delete(row)


async def _save(row: _Note) -> None:
    async with current().session() as s:
        s.add(row)


async def _create(title: str) -> _Note:
    return await _insert(_Note, title)


async def _titles(app: App) -> set[str]:
    hits = (await app.search.search(_Note, limit=100)).hits
    return {hit.document["title"] for hit in hits}


async def test_documents_are_stored_under_the_key_they_are_removed_by(app: App) -> None:
    note = await _create("Kept under search_key()")
    [hit] = (await app.search.search(_Note)).hits
    assert hit.id == hit.document["id"] == f"note-{note.id}"
    await _delete(note)
    assert await _titles(app) == set()


def test_startup_refuses_models_it_cannot_index() -> None:
    @dataclass
    class InstanceName:
        def searchable_as(self) -> str:
            return "instances"

    @dataclass
    class OtherNotes:
        __search_index__ = "notes"

    with pytest.raises(StartupError) as caught:
        App(
            Options(
                env=read_testing_env(),
                searchable_models=(_Note, _Note, InstanceName, OtherNotes),
            )
        )
    messages = [str(error) for error in caught.value.errors]
    assert len(messages) == 2
    assert "must be a classmethod" in messages[0]
    assert "_Note" in messages[1] and "OtherNotes" in messages[1]


async def test_overlapping_suppression_blocks_do_not_leak(app: App) -> None:
    first_is_open, second_is_open = asyncio.Event(), asyncio.Event()

    async def _first() -> None:
        with without_syncing_to_search():
            first_is_open.set()
            await second_is_open.wait()

    async def _second() -> None:
        await first_is_open.wait()
        assert not is_syncing_disabled()
        async with without_syncing_to_search():
            second_is_open.set()
            await asyncio.sleep(0)

    await asyncio.gather(_first(), _second())
    assert not is_syncing_disabled()


@pytest.mark.parametrize("queue", ["", "search"])
@pytest.mark.parametrize("in_transaction", [False, True])
async def test_a_failing_engine_does_not_fail_the_write(
    tmp_path: Path, in_transaction: bool, queue: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(
        tmp_path,
        search_engine=_BrokenEngine(),
        search_queue=queue,
        env={"QUEUE_DRIVER": "sync"},
    )
    reported: list[BaseException] = []
    committed: list[str] = []

    class _Reporter:
        async def report(self, exc: BaseException, **context: Any) -> None:
            if queue:  # the sync queue reports the job that failed after the commit
                assert context["phase"] == "queue.job.failed"
            else:
                assert context == {"phase": "search.sync", "model": "_Note"}
            reported.append(exc)

    monkeypatch.setattr(app, "error_reporter", _Reporter())
    try:
        async with app.scope():
            await app.migrator().run()
            if in_transaction:
                async with app.db.transaction() as tx:
                    await _create("Saved")
                    tx.after_commit(lambda: committed.append("mail"))
                assert committed == ["mail"]
            else:
                await _create("Saved")
            assert await app.db.table("notes").count() == 1
    finally:
        await app.close()
    assert [str(exc) for exc in reported] == ["engine is down"]


async def test_queued_syncs_that_run_late_index_the_current_row(tmp_path: Path) -> None:
    queue = MemoryDriver()
    app = _app(
        tmp_path,
        search_queue="search",
        env={"QUEUE_DRIVER": "memory"},
        queue_connections={"memory": queue},
    )

    async def _work() -> None:
        await Worker(app.queue, queues=("search",), stop_when_empty=True, log_jobs=False).run()

    try:
        async with app.scope():
            await app.migrator().run()
            kept, removed = await _create("Old title"), await _create("Removed")
            await _work()
            assert await _titles(app) == {"Old title", "Removed"}

            stale = [_stale_job(note) for note in (kept, removed)]
            kept.title = "New title"
            await _save(kept)
            await _delete(removed)
            await _work()
            for job in stale:
                await job.handle()
            assert await _titles(app) == {"New title"}
    finally:
        await app.close()


def _stale_job(note: _Note) -> Any:
    from karu.search import SearchSyncJob
    from karu.search._models import record_key

    return SearchSyncJob("notes", note.search_key(), record_key(note))


async def test_queued_sync_indexes_records_of_another_database(tmp_path: Path) -> None:
    app = _app(tmp_path, search_queue="search", env={"QUEUE_DRIVER": "sync"})
    other = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'other.db'}")))
    try:
        async with app.scope():
            await app.migrator().run()
            await _create_notes(Schema(other))
            note = await _insert(_Note, "Elsewhere", other)
            assert await _titles(app) == {"Elsewhere"}
            await _delete(note, db=other)
            assert await _titles(app) == set()
    finally:
        await other.close()
        await app.close()


async def test_suppression_does_not_reach_work_started_inside_the_block(app: App) -> None:
    async with app.scope():
        with without_syncing_to_search():
            await _create("Skipped")
            app.background(lambda: _create("From the background"))
            async with app.scope():
                await _create("From another unit of work")
    await app.wait_background()
    assert await _titles(app) == {"From the background", "From another unit of work"}


@pytest.mark.parametrize("queue", ["", "search"])
async def test_records_of_a_subclass(tmp_path: Path, queue: str) -> None:
    app = _app(tmp_path, search_queue=queue, env={"QUEUE_DRIVER": "sync"})
    other = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'other.db'}")))
    try:
        async with app.scope():
            await app.migrator().run()
            await _create_notes(Schema(other))
            await Schema(app.db).create(
                "drafts", lambda t: (t.string("id").primary(), t.string("title"))
            )
            await _insert(_Draft, "In a table of its own")
            for db in (app.db, other):
                pinned = await _insert(_PinnedNote, "Pinned", db)
                assert await _titles(app) == {"Pinned"}
                await _delete(pinned, db=db)
                assert await _titles(app) == set()
    finally:
        await other.close()
        await app.close()


async def test_a_subclass_is_indexed_alike_by_every_path(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _whole_record(self: Any) -> dict[str, Any]:
        return {"title": self.title, "type": type(self).__name__}

    monkeypatch.setattr(_Note, "to_searchable_array", _whole_record)
    await _insert(_PinnedNote, "Pinned")
    synced = (await app.search.search(_Note)).hits
    assert synced[0].document["type"] == "_Note"
    assert (await CommandTester(app).run("search:import")).exit_code == 0
    assert (await app.search.search(_Note)).hits == synced


async def test_entering_the_fake_twice_restores_the_real_manager(app: App) -> None:
    real, fake = app.search, fake_search(app)
    with fake, fake:
        assert app.search is not real
    assert app.search is real


def test_documents_leave_out_what_a_subclass_hides() -> None:
    class Base(orm.Model, DeclarativeBase):
        pass

    class Note(Base):
        __tablename__ = "notes"

        id: Mapped[str] = mapped_column(primary_key=True)
        title: Mapped[str]

        @classmethod
        def searchable_as(cls) -> str:
            return "notes"

        def search_key(self) -> str:
            return self.id

        def to_searchable_array(self) -> dict[str, Any]:
            return asdict(cast(Any, self))

    class Private(Note):
        token: Mapped[str] = mapped_column(info=orm.HIDDEN, default="secret")

    document = extract_document(Private(title="Shown", id="1"), model_cls=Note)
    assert document["title"] == "Shown"
    assert "token" not in document


async def test_an_unusable_index_name_does_not_fail_the_write(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported: list[str] = []

    class _Reporter:
        async def report(self, exc: BaseException, **context: Any) -> None:
            reported.append(str(exc))

    monkeypatch.setattr(app, "error_reporter", _Reporter())
    monkeypatch.setattr(_Note, "searchable_as", classmethod(lambda cls: ""))
    await _create("Saved")
    assert await app.db.table("notes").count() == 1
    assert len(reported) == 1 and "empty index name" in reported[0]


async def test_suppression_needs_a_unit_of_work() -> None:
    with pytest.raises(ScopeError, match="without_syncing_to_search"), without_syncing_to_search():
        pass


async def test_a_job_compares_documents_with_array_embeddings(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Array:
        def __eq__(self, other: object) -> Any:
            raise ValueError("The truth value of an array is ambiguous.")

        __hash__ = None

        def tolist(self) -> list[float]:
            return [1.0, 0.0]

    monkeypatch.setattr(
        _Note, "to_searchable_array", lambda self: {"title": self.title, "embedding": _Array()}
    )
    await _stale_job(await _create("With an array")).handle()
    assert await _titles(app) == {"With an array"}


async def test_a_record_deleted_while_its_job_runs_is_not_left_behind(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = await _create("Deleted by another worker")
    upsert = app.search.engine.upsert

    async def _delete_before_writing(index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        await _delete(note)
        await upsert(index, documents)

    monkeypatch.setattr(app.search.engine, "upsert", _delete_before_writing)
    await _stale_job(note).handle()
    assert await _titles(app) == set()


def test_record_keys_survive_the_queue() -> None:
    from karu.search._models import record_key

    key = uuid.uuid4()
    # The database returns a UUID for a uuid column, whatever the field's annotation says.
    from_database = _Note(id=cast(Any, key), title="")
    stored = record_key(from_database)
    assert json.loads(json.dumps(stored)) == stored
    assert stored != record_key(_Note(id=str(key), title=""))


async def test_import_reads_a_table_in_batches(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    with without_syncing_to_search():
        for n in range(7):
            await _create(f"Note {n}")
    limits: list[int] = []
    engine = app.search.engine
    upsert = engine.upsert

    async def _recorded(index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        limits.append(len(documents))
        await upsert(index, documents)

    monkeypatch.setattr(engine, "upsert", _recorded)
    result = await CommandTester(app).run("search:import", "--chunk=3")
    assert result.exit_code == 0, result.output
    assert "Imported 7 record(s)" in result.output
    assert limits == [3, 3, 1]
    assert await _titles(app) == {f"Note {n}" for n in range(7)}


async def test_import_accepts_a_loader_that_streams(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _stream() -> AsyncIterator[Any]:
        for n in range(3):
            yield _Note(id=f"id-{n}", title=f"Streamed {n}")

    monkeypatch.setattr(_Note, "all_searchable", _stream, raising=False)
    result = await CommandTester(app).run("search:import", "--chunk=2")
    assert result.exit_code == 0, result.output
    assert await _titles(app) == {"Streamed 0", "Streamed 1", "Streamed 2"}
