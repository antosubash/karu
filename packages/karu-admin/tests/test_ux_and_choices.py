"""Tests for karu-admin UX polish, accessibility, choices, and README route docs."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Browser, app_options
from karu import db, orm
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.validation import FileRule, ImageRule
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu_admin
from karu_admin import AdminPackage, Resource, Upload, anyone
from karu_admin.resources import sections_of


class Base(orm.Model, DeclarativeBase):
    """Test models for UX and choices coverage."""


class ArticleKind(StrEnum):
    NEWS_POST = "news_post"
    DEEP_DIVE = "deep_dive"


class Writer(Base):
    __tablename__ = "writers"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]


class Article(orm.SoftDeletes, Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str] = mapped_column(sa.String(80))
    body: Mapped[str] = mapped_column(sa.Text, default="")
    status: Mapped[str] = mapped_column(sa.String(20), default="draft")
    kind: Mapped[str] = mapped_column(sa.String(20), default="news_post")
    published: Mapped[bool] = mapped_column(default=False)
    featured: Mapped[bool | None] = mapped_column(default=None)
    writer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("writers.id"), default=None)
    external_id: Mapped[int | None] = mapped_column(default=None)
    hero: Mapped[str | None] = mapped_column(sa.String(200), default=None)
    attachment: Mapped[str | None] = mapped_column(sa.String(200), default=None)
    export_file: Mapped[str | None] = mapped_column(sa.String(200), default=None)
    raw_file: Mapped[str | None] = mapped_column(sa.String(200), default=None)


async def _create(schema: Schema) -> None:
    def writers(t: Blueprint) -> None:
        t.id()
        t.string("name")

    def articles(t: Blueprint) -> None:
        t.id()
        t.string("title", 80)
        t.text("body")
        t.string("status", 20)
        t.string("kind", 20)
        t.boolean("published")
        t.boolean("featured").nullable()
        t.foreign_id("writer_id").nullable()
        t.integer("external_id").nullable()
        t.string("hero", 200).nullable()
        t.string("attachment", 200).nullable()
        t.string("export_file", 200).nullable()
        t.string("raw_file", 200).nullable()
        t.soft_deletes_tz()

    await schema.create("writers", writers)
    await schema.create("articles", articles)


@asynccontextmanager
async def _panel(*resources: Resource[Any]) -> AsyncGenerator[Browser]:
    package = AdminPackage(resources=resources, can_enter=anyone)
    options = app_options(
        package,
        Migration(name="m2_articles", up=_create),
        FILESYSTEM_DISK="memory",
    )
    async with Browser(options) as client, client.refresh_database():
        users = client.app.users
        assert users is not None
        ada = await users.create(name="Ada", email="ada@example.com", password="x")
        client.acting_as(ada)
        with client.without_csrf():
            yield client


def _articles_resource(**overrides: Any) -> Resource[Article]:
    defaults: dict[str, Any] = {
        "can_create": anyone,
        "can_edit": anyone,
        "can_delete": anyone,
        "choices": {
            Article.status: (("draft", "Draft"), ("published", "Published")),
            "kind": ArticleKind,
        },
        "uploads": {
            Article.hero: Upload("heroes", rule=ImageRule(max_bytes=2_000_000)),
            Article.attachment: Upload("docs", rule=FileRule(mimes=("application/pdf",))),
            Article.export_file: Upload("exports", rule=FileRule(extensions=("csv", "tsv"))),
            Article.raw_file: Upload("raw"),
        },
    }
    defaults.update(overrides)
    return Resource(Article, **defaults)


def test_admin_css_mobile_header_drawer_table_and_form_rules() -> None:
    css = (Path(karu_admin.__file__).parent / "assets" / "admin.css").read_text(encoding="utf-8")
    assert ".account button { white-space: nowrap; flex-shrink: 0; }" in css
    assert "z-index: 40;" in css
    assert "min-height: 7.5rem;" in css
    assert 'input[type="file"] {' in css
    assert "th, tbody td.open { white-space: nowrap; }" in css
    # A row's buttons may go on a second line, so that none is off the screen; no label breaks.
    assert "tbody td button { white-space: nowrap; }" in css
    assert "h1, h2, .crumb, .notice, .problem, td.code { overflow-wrap: anywhere; }" in css
    assert "tbody td.confirm { display: block; text-align: start; }" in css
    assert ".sortable th:not(:has(a)), .sortable thead tr:not(:has(a)) { display: none; }" in css
    assert "white-space: normal;\n    overflow-wrap: break-word;" in css


async def test_form_ux_textarea_booleans_fk_labels_and_file_accept() -> None:
    async with _panel(Resource(Writer), _articles_resource()) as client:
        page = (await client.get("/admin/data/articles/new")).assert_ok()
        # Textarea defaults to 5 rows.
        page.assert_see('<textarea id="field-body" name="body" rows="5">')
        # Non-nullable boolean with default=False is pre-selected to No without blank option.
        published_select = re.search(
            r'<select id="field-published" name="published"[^>]*>(.*?)</select>',
            page.text,
            re.S,
        )
        assert published_select is not None
        assert '<option value="">' not in published_select.group(1)
        assert '<option value="false" selected>No</option>' in published_select.group(1)
        page.assert_dont_see("optional, otherwise No")
        # Nullable boolean still offers a placeholder option and optional hint.
        featured_select = re.search(
            r'<select id="field-featured" name="featured"[^>]*>(.*?)</select>',
            page.text,
            re.S,
        )
        assert featured_select is not None
        assert '<option value="">Choose…</option>' in featured_select.group(1)
        # Linked FK strips trailing _id; unlinked *_id keeps it.
        page.assert_see('<label for="field-writer_id">Writer')
        page.assert_see('<label for="field-external_id">External id')
        # File inputs derive accept from ImageRule / FileRule.
        page.assert_see('id="field-hero" name="hero" type="file" accept="image/*"')
        page.assert_see(
            'id="field-attachment" name="attachment" type="file" accept="application/pdf"'
        )
        page.assert_see('id="field-export_file" name="export_file" type="file" accept=".csv,.tsv"')
        page.assert_see('id="field-raw_file" name="raw_file" type="file">')


async def test_navigation_back_to_site_aria_and_new_copy() -> None:
    package = AdminPackage(
        resources=(Resource(Writer), _articles_resource()),
        can_enter=anyone,
    )
    options = app_options(package, Migration(name="m2_nav", up=_create), FILESYSTEM_DISK="memory")
    async with Browser(options) as client, client.refresh_database():
        login = (await client.get("/admin/login")).assert_ok()
        login.assert_see('<a href="/">Back to site</a>')

        users = client.app.users
        assert users is not None
        client.acting_as(await users.create(name="Ada", email="ada@example.com", password="x"))
        async with db.session() as session:
            session.add(Article(title="Alpha"))
            session.add(Article(title="Beta"))

        overview = (await client.get("/admin")).assert_ok()
        overview.assert_see('<a href="/">Back to site</a>')
        overview.assert_see('aria-current="page">Overview</a>')
        # Overview main column shows Resources quick-links.
        overview.assert_see("<h2>Resources</h2>")
        overview.assert_see('class="resource-links"')
        overview.assert_see('href="/admin/data/articles">Articles</a>')

        listing = (await client.get("/admin/data/articles?sort=title")).assert_ok()
        listing.assert_see_text("New Article").assert_dont_see("New: Article")
        listing.assert_see('aria-current="page">Articles</a>')
        listing.assert_see('aria-current="page">Current</a>')
        listing.assert_see('aria-sort="ascending"').assert_see("↑")

        desc = (await client.get("/admin/data/articles?sort=-title")).assert_ok()
        desc.assert_see('aria-sort="descending"').assert_see("↓")

        deleted_tab = (await client.get("/admin/data/articles?deleted=1")).assert_ok()
        deleted_tab.assert_see('aria-current="page">Deleted</a>')

        new_page = (await client.get("/admin/data/articles/new")).assert_ok()
        new_page.assert_see("<h1>New Article</h1>").assert_dont_see("New: Article")


async def test_overview_hides_inaccessible_resources_from_quick_links() -> None:
    hidden = Resource(Writer, can_view=lambda _: False)
    async with _panel(hidden, _articles_resource()) as client:
        overview = (await client.get("/admin")).assert_ok()
        overview.assert_see('href="/admin/data/articles">Articles</a>')
        overview.assert_dont_see("/admin/data/writers")


async def test_resource_choices_render_validate_and_display_labels() -> None:
    async with _panel(Resource(Writer), _articles_resource()) as client:
        form = (await client.get("/admin/data/articles/new")).assert_ok()
        form.assert_see('<option value="">Choose…</option>')
        form.assert_see('<option value="draft">Draft</option>')
        form.assert_see('<option value="published">Published</option>')
        form.assert_see('<option value="news_post">News post</option>')
        form.assert_see('<option value="deep_dive">Deep dive</option>')

        bad = await client.post(
            "/admin/data/articles/new",
            data={"title": "Hello", "status": "invalid", "kind": "news_post", "published": "false"},
        )
        bad.assert_status(422).assert_see('id="field-status-problem"')

        created = await client.post(
            "/admin/data/articles/new",
            data={
                "title": "Hello",
                "status": "published",
                "kind": "deep_dive",
                "published": "true",
            },
        )
        created.assert_redirect("/admin/data/articles/show/1")

        show = (await client.get("/admin/data/articles/show/1")).assert_ok()
        show.assert_see_text("Published").assert_see_text("Deep dive")

        listing = (await client.get("/admin/data/articles")).assert_ok()
        listing.assert_see_text("Published").assert_see_text("Deep dive")
        listing.assert_see(">ID<")


async def test_setup_locked_and_create_accessibility_polish() -> None:
    from urllib.parse import urlsplit

    from admin_app import Browser, app_options

    from karu_admin.setup import setup_url

    async with Browser(app_options(AdminPackage())) as client, client.refresh_database():
        locked = (await client.get("/admin/setup")).assert_ok()
        locked.assert_see(
            '<pre class="code-block"><code>karu admin:grant &lt;email&gt;</code></pre>'
        )
        locked.assert_see('<p class="card-foot"><a href="/">Back to site</a></p>')

        parts = urlsplit(setup_url(client.app))
        await client.get(f"{parts.path}?{parts.query}")
        create = (await client.get("/admin/setup")).assert_ok()
        create.assert_see('aria-describedby="password-hint"')
        create.assert_see('id="password-hint"')


@pytest.mark.parametrize(
    ("choices", "message"),
    [
        ({"missing": (("a", "A"),)}, "not a column"),
        ({Article.status: ()}, "must not be empty"),
        ({Article.status: (("draft", "Draft"), ("draft", "Other"))}, "repeats"),
    ],
)
def test_invalid_choices_are_rejected_at_startup(choices: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        sections_of([Resource(Article, choices=choices)])


def test_choices_and_uploads_clash_is_rejected() -> None:
    with pytest.raises(ValueError, match="both uploads= and choices="):
        sections_of(
            [
                Resource(
                    Article,
                    can_create=anyone,
                    choices={Article.hero: (("a", "A"),)},
                    uploads={Article.hero: Upload("heroes")},
                )
            ]
        )


def test_readme_documents_data_urls_route_names_and_hyphenated_slugs() -> None:
    readme = (Path(karu_admin.__file__).parents[2] / "README.md").read_text(encoding="utf-8")
    for snippet in (
        "/data/{section}",
        "/data/{section}/new",
        "/data/{section}/edit/{record}",
        "/data/{section}/delete/{record}",
        "/data/{section}/restore/{record}",
        "admin.records.index",
        "blog-posts",
    ):
        assert snippet in readme


async def test_admin_pages_emit_fallback_favicon_without_pwa() -> None:
    async with (
        Browser(app_options(AdminPackage(resources=()))) as client,
        client.refresh_database(),
    ):
        page = (await client.get("/admin/setup")).assert_ok()
        page.assert_see('<link rel="icon" href="data:,">')
