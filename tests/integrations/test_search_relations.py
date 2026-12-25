"""``__search_relations__``: a change to a related record indexes its owners again."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

from karu import App, Options, StartupError, orm
from karu.config.env import read_testing_env
from karu.migrate import Migration
from karu.queue import MemoryDriver, Worker
from karu.schema import Schema
from karu.search import MemorySearchEngine, without_syncing_to_search
from karu.testing import CommandTester


class Base(orm.Model, DeclarativeBase):
    pass


tag_links = sa.Table(
    "rel_article_tags",
    Base.metadata,
    sa.Column("article_id", sa.ForeignKey("rel_articles.id"), primary_key=True),
    sa.Column("tag_id", sa.ForeignKey("rel_tags.id"), primary_key=True),
)


class Author(Base):
    __tablename__ = "rel_authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


class Tag(Base):
    __tablename__ = "rel_tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    articles: Mapped[list[Article]] = relationship(
        secondary=tag_links, back_populates="tags", default_factory=list
    )


class Remark(Base):
    __tablename__ = "rel_remarks"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]
    translation_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("rel_translations.id"), default=None
    )


class Translation(orm.SoftDeletes, Base):
    __tablename__ = "rel_translations"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    article_id: Mapped[int | None] = mapped_column(sa.ForeignKey("rel_articles.id"), default=None)
    remarks: Mapped[list[Remark]] = relationship(default_factory=list)


class Article(Base):
    __tablename__ = "rel_articles"
    __search_relations__: ClassVar = ("translations.remarks", "author", "tags")

    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = mapped_column(sa.ForeignKey("rel_authors.id"), default=1)
    author: Mapped[Author] = relationship(init=False)
    translations: Mapped[list[Translation]] = relationship(default_factory=list)
    tags: Mapped[list[Tag]] = relationship(
        secondary=tag_links, back_populates="articles", default_factory=list
    )

    @classmethod
    def searchable_as(cls) -> str:
        return "articles"

    def search_key(self) -> str:
        return f"article-{self.id}"

    def to_searchable_array(self) -> dict[str, Any]:
        return {
            "titles": sorted(t.title for t in self.translations),
            "remarks": sorted(r.text for t in self.translations for r in t.remarks),
            "author": self.author.name,
            "tags": sorted(t.name for t in self.tags),
        }


async def _create_tables(schema: Schema) -> None:
    await schema.create("rel_authors", lambda t: (t.id(), t.string("name")))
    await schema.create("rel_tags", lambda t: (t.id(), t.string("name")))
    await schema.create("rel_articles", lambda t: (t.id(), t.big_integer("author_id")))
    await schema.create(
        "rel_article_tags",
        lambda t: (
            t.big_integer("article_id"),
            t.big_integer("tag_id"),
            t.primary(["article_id", "tag_id"]),
        ),
    )
    await schema.create(
        "rel_translations",
        lambda t: (
            t.id(),
            t.string("title"),
            t.big_integer("article_id").nullable(),
            t.timestamp_tz("deleted_at").nullable(),
        ),
    )
    await schema.create(
        "rel_remarks",
        lambda t: (t.id(), t.string("text"), t.big_integer("translation_id").nullable()),
    )


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'relations.db'}"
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
            searchable_models=(Article,),
            migrations=(Migration("0001_create_articles", up=_create_tables),),
            search_engine=MemorySearchEngine(),
            queue_connections={"memory": MemoryDriver()},
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            async with app.db.session() as s:
                s.add(Author(id=1, name="Ann"))
                s.add(Tag(id=1, name="news"))
                s.add(
                    Article(
                        id=1,
                        translations=[
                            Translation(id=1, title="One", remarks=[Remark(id=1, text="good")])
                        ],
                    )
                )
                s.add(Article(id=2))
            await _indexed(app)
            yield app
    finally:
        await app.close()


async def _indexed(app: App) -> dict[str, dict[str, Any]]:
    if app.config.search.queue:
        worker = Worker(app.queue, queues=("search",), stop_when_empty=True, log_jobs=False)
        await worker.run()
    hits = (await app.search.search(Article, limit=100)).hits
    return {hit.id: hit.document for hit in hits}


async def _first(app: App) -> dict[str, Any]:
    return (await _indexed(app))["article-1"]


async def _article(session: Any, key: int = 1) -> Article:
    return await session.get_one(
        Article,
        key,
        options=[
            selectinload(Article.translations).selectinload(Translation.remarks),
            selectinload(Article.tags),
        ],
    )


async def test_editing_a_related_record_indexes_its_owner(app: App) -> None:
    async with app.db.session() as s:
        (await s.get_one(Translation, 1)).title = "Renamed"
        (await s.get_one(Author, 1)).name = "Bea"
    found = await _first(app)
    assert found["titles"] == ["Renamed"]
    assert found["author"] == "Bea"


async def test_editing_a_nested_related_record_indexes_the_owner(app: App) -> None:
    async with app.db.session() as s:
        (await s.get_one(Remark, 1)).text = "better"
    assert (await _first(app))["remarks"] == ["better"]


async def test_adding_and_deleting_a_related_record(app: App) -> None:
    async with app.db.session() as s:
        s.add(Translation(id=2, title="Two", article_id=1))
    assert (await _first(app))["titles"] == ["One", "Two"]
    async with app.db.session() as s:
        await s.delete(await s.get_one(Translation, 2))
    assert (await _first(app))["titles"] == ["One"]


async def test_restoring_a_related_record(app: App) -> None:
    async with app.db.session() as s:
        await s.delete(await s.get_one(Translation, 1))
    assert (await _first(app))["titles"] == []
    async with app.db.session() as s:
        row = await s.get_one(Translation, 1, execution_options={"with_trashed": True})
        row.deleted_at = None
    assert (await _first(app))["titles"] == ["One"]


async def test_moving_a_related_record_indexes_both_owners(app: App) -> None:
    async with app.db.session() as s:
        (await s.get_one(Translation, 1)).article_id = 2
    found = await _indexed(app)
    assert found["article-1"]["titles"] == []
    assert found["article-2"]["titles"] == ["One"]


async def test_changing_a_relation_of_the_owner_indexes_it(app: App) -> None:
    async with app.db.session() as s:
        article = await _article(s)
        article.tags.append(await s.get_one(Tag, 1))
    assert (await _first(app))["tags"] == ["news"]
    async with app.db.session() as s:
        (await s.get_one(Tag, 1)).name = "old news"
    assert (await _first(app))["tags"] == ["old news"]
    async with app.db.session() as s:
        article = await _article(s)
        article.tags.clear()
    assert (await _first(app))["tags"] == []


async def test_a_link_made_from_the_other_side_indexes_the_owner(app: App) -> None:
    async with app.db.session() as s:
        tag = await s.get_one(Tag, 1, options=[selectinload(Tag.articles)])
        article = await s.get_one(Article, 1)  # its tags aren't loaded
        tag.articles.append(article)
    assert (await _first(app))["tags"] == ["news"]
    async with app.db.session() as s:
        tag = await s.get_one(Tag, 1, options=[selectinload(Tag.articles)])
        tag.articles.clear()
    assert (await _first(app))["tags"] == []


async def test_changing_a_nested_list_indexes_the_owner(app: App) -> None:
    async with app.db.session() as s:
        article = await _article(s)
        article.translations[0].remarks.append(Remark(id=2, text="more"))
    assert (await _first(app))["remarks"] == ["good", "more"]
    async with app.db.session() as s:
        article = await _article(s)
        article.translations[0].remarks.clear()
    assert (await _first(app))["remarks"] == []


async def test_a_rollback_and_suppressed_syncing_leave_the_index(app: App) -> None:
    with pytest.raises(RuntimeError):
        async with app.db.transaction():
            async with app.db.session() as s:
                (await s.get_one(Translation, 1)).title = "Lost"
            raise RuntimeError("stop")
    with without_syncing_to_search():
        async with app.db.session() as s:
            (await s.get_one(Translation, 1)).title = "Quiet"
    assert (await _first(app))["titles"] == ["One"]


async def test_one_record_that_fails_does_not_stop_the_others(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with app.db.session() as s:
        s.add(Translation(id=5, title="Other", article_id=2))
    await _indexed(app)
    document = Article.to_searchable_array

    def broken(article: Article) -> dict[str, Any]:
        if article.id == 1:
            raise RuntimeError("no document")
        return document(article)

    monkeypatch.setattr(Article, "to_searchable_array", broken)
    reported: list[BaseException] = []

    async def report(_reporter: object, exc: BaseException, **context: Any) -> None:
        reported.append(exc)

    monkeypatch.setattr(type(app.error_reporter), "report", report)
    async with app.db.session() as s:
        (await s.get_one(Author, 1)).name = "Bea"
    assert (await _indexed(app))["article-2"]["author"] == "Bea"
    if not app.config.search.queue:
        assert len(reported) == 1


async def test_search_import_loads_the_declared_relations(app: App) -> None:
    await app.search.flush(Article)
    result = await CommandTester(app).run("search:import")
    result.assert_success()
    assert (await _first(app))["remarks"] == ["good"]


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        (("write",), "has no relation 'write'"),
        (("writer.nope",), "Author has no relation 'nope'"),
        ("writer", "must be a tuple of names"),
    ],
)
def test_a_wrong_declaration_stops_startup(declared: Any, message: str) -> None:
    class Own(orm.Model, DeclarativeBase):
        pass

    class Author(Own):
        __tablename__ = "wrong_authors"

        id: Mapped[int] = mapped_column(primary_key=True)

    class Wrong(Own):
        __tablename__ = "wrong_books"
        __search_relations__: ClassVar = declared

        id: Mapped[int] = mapped_column(primary_key=True)
        writer_id: Mapped[int] = mapped_column(sa.ForeignKey("wrong_authors.id"))
        writer: Mapped[Author] = relationship(init=False)

        @classmethod
        def searchable_as(cls) -> str:
            return "wrong"

    with pytest.raises(StartupError, match=message):
        App(Options(env=read_testing_env({}), searchable_models=(Wrong,)))
