"""Files that are chosen in a form, for a column that holds their path."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.validation import FileRule
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, validates

from karu_admin import AdminPackage, Resource, Upload, anyone
from karu_admin.resources import sections_of

_PDF = b"%PDF-1.4 a test"


class Base(orm.Model, DeclarativeBase):
    """The base class of the models."""


class Paper(Base):
    __tablename__ = "papers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str] = mapped_column(sa.String(40))
    document: Mapped[str] = mapped_column(sa.String(200))
    cover: Mapped[str | None] = mapped_column(sa.String(200), default=None)

    @validates("title")
    def _named(self, key: str, value: str) -> str:
        if value == "refused":
            raise ValueError("not that title")
        return value


async def _create(schema: Schema) -> None:
    def papers(t: Blueprint) -> None:
        t.id()
        t.string("title", 40)
        t.string("document", 200)
        t.string("cover", 200).nullable()

    await schema.create("papers", papers)


def _resource(**given: object) -> Resource[Paper]:
    pdf = Upload("papers", rule=FileRule(max_bytes=100, mimes=("application/pdf",)))
    return Resource(
        Paper,
        can_create=anyone,
        can_edit=anyone,
        uploads={Paper.document: pdf, Paper.cover: Upload("covers")},
        **given,  # ty: ignore[invalid-argument-type]
    )


@asynccontextmanager
async def _panel(database: str) -> AsyncGenerator[Browser]:
    package = AdminPackage(resources=(_resource(),), can_enter=anyone)
    options = app_options(
        package, Migration(name="m2_papers", up=_create), DB_URL=database, FILESYSTEM_DISK="memory"
    )
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="ada@example.com", password="x"))
        with client.without_csrf():
            yield client


async def _paper() -> Paper:
    async with db.session() as session:
        return (await session.scalars(sa.select(Paper))).one()


def _pdf(content: bytes = _PDF) -> tuple[str, bytes, str]:
    return ("../../evil.pdf", content, "application/pdf")


async def _files(client: Browser, folder: str) -> list[str]:
    return await client.app.storage.disk(None).list(folder)


async def test_a_chosen_file_is_stored_and_its_path_saved(database: str) -> None:
    async with _panel(database) as client:
        page = await client.get("/admin/data/papers/new")
        page.assert_see('enctype="multipart/form-data"').assert_see('type="file"')
        page = await client.post(
            "/admin/data/papers/new", data={"title": "a"}, files={"document": _pdf()}
        )
        page.assert_redirect()
        paper = await _paper()
        assert paper.document.startswith("papers/") and paper.document.endswith(".pdf")
        assert "evil" not in paper.document
        assert paper.cover is None
        assert await client.app.storage.disk(None).get(paper.document) == _PDF


async def test_a_text_is_never_taken_as_a_path(database: str) -> None:
    async with _panel(database) as client:
        page = await client.post(
            "/admin/data/papers/new", data={"title": "a", "document": "papers/other.pdf"}
        )
        page.assert_status(422).assert_see_text("Choose a file.")
        data = {"title": "a"}
        await client.post("/admin/data/papers/new", data=data, files={"document": _pdf()})
        before = (await _paper()).document
        data = {"title": "b", "document": "papers/other.pdf", "cover": "x"}
        await client.post("/admin/data/papers/edit/1", data=data)
        paper = await _paper()
        assert (paper.title, paper.document, paper.cover) == ("b", before, None)


@pytest.mark.parametrize("title", ["refused", "x" * 41])
async def test_a_refused_record_leaves_no_file(database: str, title: str) -> None:
    async with _panel(database) as client:
        page = await client.post(
            "/admin/data/papers/new", data={"title": title}, files={"document": _pdf()}
        )
        page.assert_status(422)
        assert await _files(client, "papers") == []


async def test_the_rule_of_the_upload_is_checked(database: str) -> None:
    async with _panel(database) as client:
        for content in (b"<html></html>", _PDF + b"x" * 100):
            page = await client.post(
                "/admin/data/papers/new",
                data={"title": "a"},
                files={"document": _pdf(content)},
            )
            page.assert_status(422).assert_see('id="field-document-problem"')
        assert await _files(client, "papers") == []


async def test_a_file_is_replaced_kept_or_removed(database: str) -> None:
    async with _panel(database) as client:
        files = {"document": _pdf(), "cover": ("c.pdf", _PDF, "application/pdf")}
        await client.post("/admin/data/papers/new", data={"title": "a"}, files=files)
        first = await _paper()
        page = await client.get("/admin/data/papers/edit/1")
        page.assert_see_text(f"Current file: {first.document}")
        page.assert_see('name="_remove-cover"').assert_dont_see('name="_remove-document"')
        await client.post(
            "/admin/data/papers/edit/1", data={"title": "a"}, files={"document": _pdf()}
        )
        second = await _paper()
        assert second.document != first.document and second.cover == first.cover
        await client.post("/admin/data/papers/edit/1", data={"title": "a", "_remove-cover": "1"})
        assert (await _paper()).cover is None
        # The app decides what happens to old files.
        assert len(await _files(client, "papers")) == 2


async def test_a_refused_change_keeps_the_old_file_and_no_new_one(database: str) -> None:
    async with _panel(database) as client:
        data = {"title": "a"}
        await client.post("/admin/data/papers/new", data=data, files={"document": _pdf()})
        before = (await _paper()).document
        page = await client.post(
            "/admin/data/papers/edit/1", data={"title": "refused"}, files={"document": _pdf()}
        )
        page.assert_status(422).assert_see_text(f"Current file: {before}")
        assert await _files(client, "papers") == [before]


async def test_a_change_that_the_form_refuses_comes_back(database: str) -> None:
    async with _panel(database) as client:
        files = {"document": _pdf(), "cover": ("c.pdf", _PDF, "application/pdf")}
        await client.post("/admin/data/papers/new", data={"title": "a"}, files=files)
        before = (await _paper()).document
        page = await client.post(
            "/admin/data/papers/edit/1",
            data={"title": "b", "_remove-cover": "1"},
            files={"document": _pdf(b"<html></html>")},
        )
        page.assert_status(422).assert_see('id="field-document-problem"')
        page.assert_see_text(f"Current file: {before}").assert_see('value="1" checked')
        page = await client.post(
            "/admin/data/papers/edit/1", data={"title": "x" * 41}, files={"document": _pdf()}
        )
        page.assert_status(422).assert_see('id="field-title-problem"')
        assert len(await _files(client, "papers")) == 1


async def test_a_file_that_cant_be_deleted_hides_nothing(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _panel(database) as client:
        disk, tried = client.app.storage.disk(None), []

        async def broken(path: str) -> None:
            tried.append(path)
            raise OSError("no")

        monkeypatch.setattr(disk, "delete", broken)
        files = {"document": _pdf(), "cover": ("c.pdf", _PDF, "application/pdf")}
        page = await client.post("/admin/data/papers/new", data={"title": "refused"}, files=files)
        page.assert_status(422).assert_see_text("not that title")
        assert len(tried) == 2


async def test_no_transaction_is_open_while_a_file_is_stored(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _panel(database) as client:
        disk, session = client.app.storage.disk(None), db.session
        put, writing, open_then = disk.put_stream, [], []

        @asynccontextmanager
        async def counted(*, read_only: bool = False) -> AsyncGenerator[object]:
            async with session(read_only=read_only) as opened:
                writing.append(not read_only)
                try:
                    yield opened
                finally:
                    writing.pop()

        async def watched(path: str, chunks: object, **given: object) -> None:
            open_then.append(any(writing))
            await put(path, chunks, **given)  # ty: ignore[invalid-argument-type]

        monkeypatch.setattr(db, "session", counted)
        monkeypatch.setattr(disk, "put_stream", watched)
        data = {"title": "a"}
        await client.post("/admin/data/papers/new", data=data, files={"document": _pdf()})
        await client.post("/admin/data/papers/edit/1", data=data, files={"document": _pdf()})
        assert open_then == [False, False]


@pytest.mark.parametrize(
    ("uploads", "message"),
    [
        ({Paper.id: Upload()}, "text column"),
        ({Paper.title: Upload()}, "too short"),
        ({Paper.document: Upload("../up")}, "bad folder"),
    ],
)
def test_a_column_that_cant_hold_a_path_is_refused(uploads: object, message: str) -> None:
    resource = Resource(Paper, can_edit=anyone, uploads=uploads)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match=message):
        sections_of([resource])
