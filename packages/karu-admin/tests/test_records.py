"""The pages that list and show the app's records."""

from __future__ import annotations

import html
import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

import pytest
import sqlalchemy as sa
from admin_app import Base, Browser, User, app_options
from karu import db, orm
from karu.log import SECRET_KEYS
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing import record_queries
from sqlalchemy.orm import Mapped, column_property, foreign, mapped_column, relationship

from karu_admin import AdminPackage, Resource
from karu_admin.sensitive import names_secret


class Mood(Enum):
    CALM = "calm"
    LOUD = "loud"


class Post(orm.SoftDeletes, orm.Timestamps, Base):
    __tablename__ = "blog_posts"
    __route_key__ = "title"  # the panel doesn't use it: two posts can have the same title

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    body: Mapped[str | None] = mapped_column(sa.Text, default=None)
    author_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id"), default=None)
    draft: Mapped[bool] = mapped_column(default=False)
    price: Mapped[Decimal | None] = mapped_column(orm.Numeric(10, 2), default=None)
    mood: Mapped[Mood] = mapped_column(default=Mood.CALM)
    tags: Mapped[list[str] | None] = mapped_column(orm.Json, default=None)
    review_note: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)
    private_note: Mapped[str | None] = mapped_column(orm.EncryptedText, default=None)
    share_token: Mapped[str | None] = mapped_column(default=None)
    title_length = column_property(sa.func.length(sa.literal_column("title")))


class Plan(Enum):
    PRO = "PRO/yearly"


class Setting(Base):
    """Has a key that isn't a number, eager relations, and a reference to an unknown table."""

    __tablename__ = "settings"

    code: Mapped[Plan] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"))
    legacy_id: Mapped[int | None] = mapped_column(sa.ForeignKey("legacy.id"), default=None)
    motto: Mapped[str] = mapped_column("password_hash", default="s3cr4")
    owner: Mapped[User] = relationship(init=False, lazy="joined")
    posts: Mapped[list[Post]] = relationship(
        init=False,
        lazy="joined",
        viewonly=True,
        primaryjoin=lambda: foreign(Post.author_id) == Setting.owner_id,
    )


class Page(Base):
    """A page of the site, by its path. Some kinds have more columns."""

    __tablename__ = "pages"
    __mapper_args__ = {  # noqa: RUF012
        "polymorphic_on": "kind",
        "polymorphic_identity": "page",
        "with_polymorphic": "*",
    }

    path: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(init=False)


class ClosedPage(Page):
    __mapper_args__ = {"polymorphic_identity": "closed"}  # noqa: RUF012

    door_code: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)


class SecretPage(Page):
    """Is read by a second query when a page is loaded as a model."""

    __mapper_args__ = {"polymorphic_identity": "secret", "polymorphic_load": "selectin"}  # noqa: RUF012

    door_plan: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)


class Ticket(orm.Uuid7Key, Base):
    __tablename__ = "tickets"


class ResetLink(Base):
    __tablename__ = "reset_links"

    token: Mapped[str] = mapped_column(primary_key=True)


class Manager(User):
    """Some of the users, in their table."""


class Seat(Base):
    __tablename__ = "seats"

    row: Mapped[int] = mapped_column(primary_key=True)
    place: Mapped[int] = mapped_column(primary_key=True)


def _define_posts(t: Blueprint) -> None:
    t.id()
    t.string("title")
    t.text("body").nullable()
    t.foreign_id("author_id").nullable()
    t.boolean("draft")
    t.decimal("price", 10, 2).nullable()
    t.string("mood")
    t.json("tags").nullable()
    t.string("review_note").nullable()
    t.text("private_note").nullable()
    t.string("share_token").nullable()
    t.timestamps_tz()
    t.soft_deletes_tz()


async def _create_posts(schema: Schema) -> None:
    await schema.create("blog_posts", _define_posts)


POSTS = Migration(name="m2_create_posts", up=_create_posts)


def _define_settings(t: Blueprint) -> None:
    t.string("code").primary()
    t.big_integer("owner_id")
    t.big_integer("legacy_id").nullable()
    t.string("password_hash")


def _define_pages(t: Blueprint) -> None:
    t.string("path").primary()
    t.string("kind")
    t.string("door_code").nullable()
    t.string("door_plan").nullable()


async def _create_unusual(schema: Schema) -> None:
    await schema.create("settings", _define_settings)
    await schema.create("pages", _define_pages)
    await schema.create("tickets", lambda t: t.uuid("id").primary())


UNUSUAL = Migration(name="m3_create_unusual", up=_create_unusual)


def _panel(*resources: Resource[Any]) -> AdminPackage:
    return AdminPackage(resources=resources, can_enter=lambda user: True)


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    panel = _panel(Resource(Post, label="Articles"), Resource(User))
    options = app_options(panel, POSTS, DB_URL=database)
    async with Browser(options) as browser, browser.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="secret-hash"))
        browser.acting_as(ada)
        yield browser


async def _save(*posts: Post) -> None:
    async with db.session() as session:
        for post in posts:
            session.add(post)
            await session.flush()  # so that the ids follow the order


def _titles(page: Any) -> list[str]:
    known = ("Apple", "Banana", "Cherry", "100% juice", "100 juices")
    places = {title: page.text.find(f">{title}</td>") for title in known}
    return sorted((t for t, place in places.items() if place > 0), key=lambda t: places[t])


async def test_the_menu_leads_to_the_lists(client: Browser) -> None:
    page = (await client.get("/admin")).assert_ok()
    page.assert_see('href="/admin/data/blog-posts"').assert_see_text("Articles")
    page.assert_see('href="/admin/data/users"').assert_see_text("Users")


async def test_a_list_is_newest_first_and_can_be_sorted(client: Browser) -> None:
    await _save(Post(title="Banana"), Post(title="Apple"), Post(title="Cherry"))
    base = "/admin/data/blog-posts"
    assert _titles(await client.get(base)) == ["Cherry", "Apple", "Banana"]
    page = await client.get(f"{base}?sort=title")
    assert _titles(page) == ["Apple", "Banana", "Cherry"]
    page.assert_see('aria-sort="ascending"').assert_see(f'href="{base}?sort=-title"')
    assert _titles(await client.get(f"{base}?sort=-title")) == ["Cherry", "Banana", "Apple"]
    # A phone shows the headings as a row of links, and dates are marked to keep them readable.
    page.assert_see('<table class="sortable">').assert_see('data-label="Sort by"')
    users = await client.get("/admin/data/users")
    users.assert_see('<td class="when" data-label="Created at">')


@pytest.mark.parametrize("name", ["review_note", "private_note", "share_token", "nope", "", "tags"])
async def test_a_list_cannot_be_sorted_by_what_it_does_not_show(client: Browser, name: str) -> None:
    """The order alone would tell something about a hidden value."""
    await _save(Post(title="Banana", review_note="a"), Post(title="Apple", review_note="b"))
    page = await client.get(f"/admin/data/blog-posts?sort={name}")
    assert _titles(page.assert_ok()) == ["Apple", "Banana"]
    page.assert_dont_see("aria-sort")


async def test_a_search_looks_in_text_and_finds_ids(client: Browser) -> None:
    await _save(
        Post(title="Apple", body="Round and red", review_note="needle"),
        Post(title="100% juice", share_token="needle"),
        Post(title="100 juices"),
    )

    async def found(term: str) -> list[str]:
        page = await client.get("/admin/data/blog-posts", params={"q": term, "sort": "id"})
        return _titles(page.assert_ok())

    assert await found("RED") == ["Apple"]
    assert await found("0% j") == ["100% juice"]
    assert await found("3") == ["100 juices"]
    assert await found("needle") == []
    assert await found("x' OR 1=1 --") == []
    nul = await client.get("/admin/data/blog-posts", params={"q": "x\x00' OR 1=1 --"})
    nul.assert_status(400).assert_dont_see("Apple")
    assert await found("9" * 30) == []


async def test_a_long_list_has_pages(client: Browser) -> None:
    await _save(*(Post(title=f"Post {n}") for n in range(30)))
    page = await client.get("/admin/data/blog-posts?q=Post&sort=id")
    page.assert_see_text("30 records").assert_see_text("Page 1 of 2").assert_dont_see("Post 25<")
    page.assert_see('href="/admin/data/blog-posts?q=Post&amp;sort=id&amp;page=2"')
    page = await client.get("/admin/data/blog-posts?q=Post&sort=id&page=2")
    page.assert_see(">Post 25</td>").assert_dont_see('rel="next"')
    (await client.get("/admin/data/blog-posts?page=x")).assert_status(400)


async def test_a_record_shows_its_fields(client: Browser) -> None:
    await _save(
        Post(
            title="<b>Apple</b>",
            body="One\nTwo",
            author_id=1,
            draft=True,
            price=Decimal("9.50"),
            mood=Mood.LOUD,
            tags=["a", "b"],
        )
    )
    page = (await client.get("/admin/data/blog-posts/show/1")).assert_ok()
    page.assert_see("&lt;b&gt;Apple&lt;/b&gt;").assert_see("One\nTwo").assert_see_text("9.50")
    page.assert_see_text("Yes").assert_see_text("loud").assert_see_text("Title length")
    page.assert_see('<a href="/admin/data/users/show/1">Ada</a>')
    page.assert_see(str(datetime.now(UTC).year))
    (await client.get("/admin/data/users/show/1")).assert_ok().assert_see_text("ada@example.com")


async def test_hidden_fields_are_not_even_read(client: Browser) -> None:
    await _save(Post(title="Apple", review_note="s3cr1", private_note="s3cr2", share_token="s3cr3"))
    for path in ("blog-posts", "blog-posts/show/1", "users", "users/show/1"):
        with record_queries(client) as queries:
            page = (await client.get(f"/admin/data/{path}")).assert_ok()
        page.assert_dont_see("s3cr").assert_dont_see("secret-hash")
        # The count wraps the whole query, but only a number leaves the database.
        read = [q.sql for q in queries if "blog_posts" in q.sql and "count(*)" not in q.sql]
        for name in ("review_note", "private_note", "share_token", "Review note", "Password"):
            page.assert_dont_see(name)
            assert name not in " ".join(read)


async def test_what_is_not_there_is_a_404(client: Browser) -> None:
    await _save(Post(title="Apple"))
    async with db.session() as session:
        await session.delete(await session.get_one(Post, 1))
    for path in ("nope", "nope/show/1", "blog-posts/show/1", "blog-posts/show/x", "admin-members"):
        (await client.get(f"/admin/data/{path}")).assert_not_found()
    (await client.get("/admin/data/blog-posts")).assert_see_text("0 records")


async def test_a_model_can_be_kept_from_some_admins() -> None:
    panel = _panel(Resource(Post), Resource(User, can_view=lambda user: user.name == "Eve"))
    async with Browser(app_options(panel, POSTS)) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        await _save(Post(title="Apple", author_id=1))
        client.acting_as(ada)
        (await client.get("/admin")).assert_dont_see("/admin/data/users")
        (await client.get("/admin/data/blog-posts/show/1")).assert_dont_see("/admin/data/users")
        (await client.get("/admin/data/users")).assert_forbidden()
        (await client.get("/admin/data/users/show/1")).assert_forbidden()


async def test_unusual_models_work_too(database: str) -> None:
    panel = _panel(Resource(Manager, name="managers"), Resource(Setting))
    options = app_options(panel, POSTS, UNUSUAL, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="s3cr5"))
            await session.flush()
            row = "INSERT INTO settings VALUES ('PRO/yearly', 1, NULL, 's3cr4')"
            await session.execute(sa.text(row))  # a session can't save it without the other table
        await _save(Post(title="Apple", author_id=1), Post(title="Banana", author_id=1))
        client.acting_as(ada)
        page = (await client.get("/admin/data/settings")).assert_ok()
        page.assert_see_text("1 record").assert_dont_see("s3cr")
        page.assert_dont_see("/admin/data/managers/show")  # not every user is one
        address = "/admin/data/settings/show/PRO%252Fyearly"
        page.assert_see(f'href="{address}"')
        (await client.get(address)).assert_ok().assert_see_text("PRO/yearly")
        for term, count in (("PRO/yearly", 1), ("5551234567", 0), ("apple", 0)):
            page = await client.get("/admin/data/settings", params={"q": term})
            page.assert_ok().assert_see_text(f"{count} record")


async def test_any_key_leads_to_its_record(database: str) -> None:
    options = app_options(_panel(Resource(Page), Resource(Ticket)), UNUSUAL, DB_URL=database)
    async with Browser(options) as client, client.refresh_database():
        paths = ("/", "/about", "about", "docs/", "..", "100%2F", "Ä b?c#d", "a.b")
        async with db.session() as session:
            session.add_all([Page(path=path) for path in paths])
            session.add(ClosedPage(path="closed", door_code="s3cr6"))
            session.add(SecretPage(path="secret", door_plan="s3cr7"))
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
            session.add(ticket := Ticket())
        client.acting_as(ada)
        page = await client.get("/admin/data/pages")
        links = set(re.findall(r'href="(/admin/data/pages/show/[^"]+)"', page.text))
        assert len(links) == len(paths) + 2
        titles = [
            re.search(r"<h1>(.*?)</h1>", (await client.get(link)).assert_ok().text)
            for link in links
        ]
        found = {html.unescape(title[1]) for title in titles if title}
        assert found == {*paths, "closed", "secret"}
        with record_queries(client) as queries:
            (await client.get("/admin/data/pages")).assert_ok()
        assert "door_" not in " ".join(q.sql for q in queries if "count(*)" not in q.sql)
        for term in (str(ticket.id), ticket.id.hex):
            page = await client.get("/admin/data/tickets", params={"q": term})
            page.assert_see_text("1 record")


@pytest.mark.parametrize(
    "name",
    [
        *("api_keys", "apiToken", "pw_hash", "token_expiry", "passwordhash", "pwd"),
        *("totp_seed", "verification_code", "two_factor_code", "twoFactorCode", "backup_codes"),
        *("encryption_key", "userEncryptionKeys", "jwt", "jwtKey", "email_verification_code"),
    ],
)
def test_names_that_sound_secret(name: str) -> None:
    assert names_secret(name)


def test_the_names_that_logs_leave_out_sound_secret() -> None:
    assert [name for name in SECRET_KEYS if not names_secret(name)] == []


@pytest.mark.parametrize(
    "name",
    [
        *("author_id", "keyboard", "pinned", "hashtag", "key", "code", "postal_code"),
        *("country_code", "zip_code", "promo_code", "two_factor_enabled", "seed", "sort_key"),
        *("email_verified_at", "verification_status", "encryption_enabled", "idempotency_key"),
    ],
)
def test_names_that_do_not(name: str) -> None:
    assert not names_secret(name)


async def test_the_app_chooses_the_columns() -> None:
    posts = Resource(Post, name="writing", columns=(Post.title, Post.share_token), search=())
    async with Browser(app_options(_panel(posts), POSTS)) as client, client.refresh_database():
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        client.acting_as(ada)
        await _save(Post(title="Apple", body="Round", share_token="public-one"))
        page = (await client.get("/admin/data/writing")).assert_ok()
        page.assert_see_text("public-one").assert_dont_see('role="search"')
        page.assert_dont_see_text("Round")


@pytest.mark.parametrize(
    ("resources", "problem"),
    [
        ((Resource(Post), Resource(Post)), "Two resources are called 'blog-posts'"),
        ((Resource(Seat),), "its key has several columns"),
        ((Resource(Post, columns=(User.name,)),), "is not a column of Post"),
        ((Resource(Post, columns=(Post.review_note,)),), "is hidden or encrypted"),
        ((Resource(Post, search=(Post.private_note,)),), "is hidden or encrypted"),
        ((Resource(Post, search=(Post.draft,)),), "it isn't text"),
        ((Resource(Mood),), "takes a model class"),
        ((Resource(ResetLink),), "sounds secret"),
    ],
)
async def test_a_mistake_stops_the_start(resources: Any, problem: str) -> None:
    with pytest.raises(Exception, match=problem):
        async with Browser(app_options(_panel(*resources), POSTS)):
            pass


async def test_an_empty_list_says_why_and_what_to_do(client: Browser) -> None:
    base = "/admin/data/blog-posts"
    (await client.get(base)).assert_see_text("No records yet.")
    await _save(Post(title="Banana"))
    page = await client.get(f"{base}?q=zzz")
    page.assert_see_text("Nothing matches “zzz”.").assert_see(f'href="{base}">Show all</a>')
    page = await client.get(f"{base}?page=9")
    page.assert_see_text("There is nothing on this page.").assert_see("Go to the first page")
    page.assert_dont_see("Page 9 of")
    (await client.get(f"{base}?deleted=1")).assert_see_text("No deleted records.")


async def test_a_missing_page_says_what_may_have_happened(client: Browser) -> None:
    page = (await client.get("/admin/data/blog-posts/show/999")).assert_not_found()
    page.assert_see_text("It may have been deleted, or the address is wrong.")
