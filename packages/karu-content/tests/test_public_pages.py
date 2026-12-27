"""What public pages and feeds keep in the cache, and how much work they are."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import karu_pages
import pytest
import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    sign_in,
)
from karu import dates, db
from karu_pages import PagesPackage
from karu_pages.caching import bump_cache_generation
from karu_pages.models import FormSubmission, SyncedBlock
from sqlalchemy import Engine, event

from karu_content import (
    Collection,
    ContentEntry,
    ContentEntryTag,
    ContentPackage,
    ContentSnapshot,
    ContentTag,
    Field,
    anyone,
)
from karu_content.caching import bump_content_cache_generation
from karu_content.collections import validate_custom_fields


def _entry(slug: str, **values: Any) -> ContentEntry:
    values = {"title": slug, "status": "published", "published_at": dates.now(), **values}
    return ContentEntry(collection_slug="articles", slug=slug, **values)


async def _add(client: Browser, *rows: object) -> None:
    async with client.app.scope(), db.session() as session:
        session.add_all(rows)


def _shows(slug: str) -> dict[str, Any]:
    return {"id": f"b-{slug}", "type": "synced-block", "props": {"synced_slug": slug}}


async def _unpublish(client: Browser) -> None:
    async with client.app.scope():
        async with db.session() as session:
            for entry in (await session.scalars(ContentEntry.published())).all():
                entry.status = "draft"
        await bump_content_cache_generation()


@pytest.mark.parametrize("address", ["/articles", "/articles/gone", "/articles/rss.xml"])
async def test_an_entry_unpublished_while_it_is_read_is_not_kept(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("gone", title="Soon gone"))

        from karu_content.handlers import feeds, public

        def after_reading(real: Any) -> Any:
            async def store(*args: Any, **kwargs: Any) -> None:
                await _unpublish(client)
                await real(*args, **kwargs)

            return store

        for module in (feeds, public):
            real = module.put_cached_payload
            monkeypatch.setattr(module, "put_cached_payload", after_reading(real))

        assert "Soon gone" in (await client.get(address)).assert_ok().text
        assert "Soon gone" not in (await client.get(address)).text


async def test_an_entry_shows_a_changed_synced_section() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        heading = {"id": "h", "type": "heading", "props": {"text": "Before"}}
        section = SyncedBlock(name="note", slug="note", blocks=[heading])
        await _add(client, _entry("e", body_format="blocks", blocks=[_shows("note")]), section)
        (await client.get("/articles/e")).assert_see("Before")

        async with client.app.scope():
            async with db.session() as session:
                found = await session.get(SyncedBlock, section.id)
                assert found is not None
                found.blocks = [{**heading, "props": {"text": "After"}}]
            await bump_cache_generation()

        (await client.get("/articles/e")).assert_see("After").assert_dont_see("Before")


async def test_a_page_number_past_the_end_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    from karu_content.handlers import public

    kept: list[str] = []

    async def store(key: str, *_args: Any, **_kwargs: Any) -> None:
        kept.append(key)

    monkeypatch.setattr(public, "put_cached_payload", store)
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, *(_entry(f"e{i}") for i in range(13)))
        for page in (1, 2, 3, 4, 10**30, -1):
            (await client.get(f"/articles?page={page}")).assert_ok()

    assert kept == ["index:articles:en::1", "index:articles:en::2", "index:articles:en::1"]


async def test_search_takes_the_words_as_they_are() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("a", title="100% wool"), _entry("b", title="100 sheep"))

        found = await client.get("/articles", params={"q": "100%"})
        found.assert_ok().assert_see("100% wool").assert_dont_see("100 sheep")
        (await client.get("/articles", params={"q": "x" * 60_000})).assert_ok()
        (await client.get("/articles", params={"q": "\x00"})).assert_status(400)


async def test_nested_sections_are_each_read_once() -> None:
    sections = [SyncedBlock(name="s0", slug="s0", blocks=[_shows("none")])]
    for level in range(1, 5):
        blocks = [_shows(f"s{level - 1}")] * 20
        sections.append(SyncedBlock(name=f"s{level}", slug=f"s{level}", blocks=blocks))

    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e", body_format="blocks", blocks=[_shows("s4")]), *sections)
        statements: list[str] = []

        def count(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            if statement.startswith("SELECT"):
                statements.append(statement)

        event.listen(Engine, "before_cursor_execute", count)
        try:
            async with asyncio.timeout(60):
                (await client.get("/articles/e")).assert_ok()
        finally:
            event.remove(Engine, "before_cursor_execute", count)

    assert 0 < len(statements) < 40


async def test_a_live_block_deep_in_sections_keeps_the_entry_out_of_the_cache() -> None:
    feed = {"id": "f", "type": "content-feed", "props": {"collection": "articles"}}
    sections = [SyncedBlock(name="s0", slug="s0", blocks=[feed])]
    for level in range(1, 10):
        blocks = [_shows(f"s{level - 1}")]
        sections.append(SyncedBlock(name=f"s{level}", slug=f"s{level}", blocks=blocks))

    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e", body_format="blocks", blocks=[_shows("s9")]), *sections)
        page = await client.get("/articles/e")

    page.assert_see("kc-block-feed")
    page.assert_see('<span class="kp-card-arrow" aria-hidden="true"></span></a>')
    assert page.headers["cache-control"] == "public, no-cache"


async def test_feeds_leave_out_characters_that_xml_lacks() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e", title="Ti\x0btle \U0001f600", author_name="A\x1b<b>"))
        for feed in ("rss", "atom"):
            document = (await client.get(f"/articles/{feed}.xml")).assert_ok()
            root = ET.fromstring(document.text)  # noqa: S314 - our own feed
            titles = [node.text for node in root.iter()]
            assert "Title \U0001f600" in titles


@pytest.mark.parametrize("number", ["nan", "inf", "-Infinity", "1e400"])
def test_a_number_field_takes_only_numbers(number: str) -> None:
    collection = Collection("a", "A", fields=(Field("price", "Price", kind="number"),))

    assert set(validate_custom_fields(collection, {"price": number})[1]) == {"field_price"}
    assert validate_custom_fields(collection, {"price": "1.5"}) == ({"price": 1.5}, {})


async def test_content_blocks_use_the_builders_styles_and_hide_the_spam_trap() -> None:
    blocks = [
        {"id": "f", "type": "content-feed", "props": {"collection": "articles"}},
        {"id": "n", "type": "newsletter-signup", "props": {}},
    ]
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e", body_format="blocks", blocks=blocks))
        page = (await client.get("/articles/e")).assert_ok()
        styles = (await client.get("/vendor/content/content.css")).assert_ok().text

    # The rules of pages.css, which every builder page loads, and no rules of this package.
    for used in ("kp-card ", "kp-form-block", "kp-btn-primary", 'class="kp-hp-field"'):
        assert used in page.text
    # Off to the left, the trap let a right-to-left page scroll thousands of pixels sideways.
    assert "-9999px" not in styles


def _region(slug: str, *blocks: dict[str, Any]) -> SyncedBlock:
    return SyncedBlock(name=slug, slug=slug, blocks=list(blocks))


def _heading(text: str) -> dict[str, Any]:
    return {"id": "h", "type": "heading", "props": {"text": text}}


_CONTACT = {
    "id": "ask",
    "type": "form",
    "props": {
        "fields": [{"name": "email", "label": "Email", "kind": "email", "required": True}],
        "submit_label": "Send",
    },
}


@pytest.mark.parametrize("address", ["/articles", "/articles/e"])
async def test_content_pages_look_like_the_rest_of_the_site(address: str) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e"))
        own = (await client.get(address)).assert_ok().text
        assert "/_karu/theme.css" in own
        assert "kc-header" in own

        await _add(
            client,
            _region("site-header", _heading("Top of the site")),
            _region("site-footer", _heading("Bottom of the site")),
        )
        async with client.app.scope():
            await bump_cache_generation()
        page = (await client.get(address)).assert_ok()

    page.assert_see("Top of the site").assert_see("Bottom of the site")
    assert "kc-header" not in page.text  # the site's header takes the place of the package's
    assert "/vendor/pages/pages.css" in page.text


@pytest.mark.parametrize(
    ("address", "action"),
    [
        ("/articles/e", "/articles/_forms/ask/e?locale=en"),
        ("/articles", "/articles/_forms/ask?lang=en"),
    ],
)
async def test_a_form_in_the_site_footer_can_be_sent_from_content_pages(
    address: str, action: str
) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e"), _region("site-footer", _CONTACT))
        page = (await client.get(address)).assert_ok()
        assert f'action="{action}"' in page.text

        refused = await client.post(action, data={"email": "not one"})
        refused.assert_status(422).assert_see("must be a valid email address")
        assert refused.headers["cache-control"] == "private, no-store"

        sent = await client.post(action, data={"email": "a@example.com"})
        sent.assert_status(303)
        assert sent.headers["location"].endswith("#kp-sent-ask")
        async with client.app.scope(), db.session() as session:
            kept = (await session.scalars(sa.select(FormSubmission))).all()

    assert [row.data for row in kept] == [{"email": "a@example.com"}]


async def test_a_collection_can_leave_out_the_editor() -> None:
    collections = (Collection(slug="articles", label="Articles", show_author=False),)
    options = app_options(ContentPackage(can_edit=anyone, collections=collections))
    async with Browser(options) as client, client.refresh_database():
        await _add(client, _entry("e", author_name="Ada Editor"))
        for address in ("/articles", "/articles/e", "/articles/atom.xml"):
            (await client.get(address)).assert_ok().assert_dont_see("Ada Editor")


async def test_an_entry_page_is_in_the_language_of_the_entry() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(
            client,
            _entry("e", locale="ar", title="الأنهار"),
            _region("site-header", _heading("Top")),
            _region("site-header-ar", _heading("أعلى الموقع")),
        )
        page = (await client.get("/articles/e?locale=ar")).assert_ok()

    assert '<html lang="ar" dir="rtl">' in page.text
    page.assert_see("أعلى الموقع")


async def test_a_snapshot_of_builder_blocks_is_previewed_with_their_styles() -> None:
    blocks = [_heading("Built")]
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, body_format="blocks")
        async with client.app.scope(), db.session() as session:
            found = await session.get(ContentEntry, entry_id)
            assert found is not None
            found.blocks = blocks
        await client.post(f"/content-studio/entries/{entry_id}/snapshots", data={"_token": token})
        async with client.app.scope(), db.session() as session:
            newest = await session.scalar(sa.select(sa.func.max(ContentSnapshot.id)))
        page = (await client.get(f"/content-studio/snapshots/{newest}/preview")).assert_ok()

    page.assert_see("Built")
    assert "/vendor/pages/pages.css" in page.text


async def test_lists_and_feeds_show_one_language() -> None:
    blocks = [{"id": "f", "type": "content-feed", "props": {"collection": "news"}}]
    async with Browser(app_options()) as client, client.refresh_database():
        news = ContentEntry(
            collection_slug="news",
            slug="n",
            title="Only in English",
            status="published",
            published_at=dates.now(),
        )
        await _add(
            client,
            _entry("e", title="English piece"),
            _entry("e", locale="ar", title="Arabic piece"),
            _entry("page", body_format="blocks", blocks=blocks, locale="ar"),
            news,
        )
        for address in ("/articles", "/articles/rss.xml", "/articles/atom.xml"):
            english = (await client.get(address)).assert_ok()
            english.assert_see("English piece").assert_dont_see("Arabic piece")
            arabic = (await client.get(f"{address}?locale=ar")).assert_ok()
            arabic.assert_see("Arabic piece").assert_dont_see("English piece")
        # A language with nothing in it gets the default one, and the block does the same.
        (await client.get("/articles/page?locale=ar")).assert_see("Only in English")
        entry = (await client.get("/articles/e")).assert_ok()

    assert 'hreflang="ar" href="http://testserver/articles/e?locale=ar"' in entry.text
    assert 'hreflang="en" href="http://testserver/articles/e"' in entry.text


async def test_a_refused_form_keeps_the_list_and_tags_find_their_entry() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await _add(client, _entry("e", title="Arabic piece", locale="ar"))
        async with client.app.scope(), db.session() as session:
            tag = ContentTag(name="only", slug="only")
            session.add(tag)
            await session.flush()
            entry = (await session.scalars(ContentEntry.published())).one()
            session.add(ContentEntryTag(entry_id=entry.id, tag_id=tag.id))
        await _add(client, _region("site-footer", _CONTACT))

        # The list falls back to all languages; a form sent from it doesn't change that.
        shown = (await client.get("/articles")).assert_ok().text
        action = re.search(r'action="(/articles/_forms/ask[^"]*)"', shown)
        assert action is not None
        refused = await client.post(action[1].replace("&amp;", "&"), data={"email": "no"})
        refused.assert_status(422).assert_see("Arabic piece")

        page = await client.get("/articles/e?locale=ar")
        assert 'href="/articles?tag=only&amp;locale=ar"' in page.text
        # Another collection may have nothing in this language: its link names none.
        assert 'href="http://testserver/news"' in page.text


async def test_videos_play_from_the_hosts_the_builder_allows() -> None:
    pages = PagesPackage(can_edit=anyone, allowed_embed_hosts=("player.vimeo.com",))
    options = app_options()
    options = replace(options, packages=(pages, *options.packages))
    async with Browser(options) as client, client.refresh_database():
        for address, framed in (
            ("/articles", "SAMEORIGIN"),
            ("/content-studio/login", "DENY"),
        ):
            response = await client.get(address)
            response.assert_ok()
            policy = response.headers["content-security-policy"]
            assert "frame-src 'self' https://player.vimeo.com;" in policy, address
            assert response.headers["x-frame-options"] == framed, address


async def test_form_errors_are_in_the_language_of_the_page_that_holds_the_form() -> None:
    spanish = replace(app_options(), locales_path=str(Path(karu_pages.__file__).parent / "locales"))
    async with Browser(spanish) as client, client.refresh_database():
        await _add(client, _entry("e"), _region("site-footer", _CONTACT))
        refused = await client.post(
            "/articles/_forms/ask/e?locale=en",
            data={"email": "not one"},
            headers={"accept-language": "es"},
        )
        refused.assert_status(422).assert_see("Email must be a valid email address.")
