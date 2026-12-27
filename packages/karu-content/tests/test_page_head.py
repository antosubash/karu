"""Readers find the other languages of a page, and shared links have a title card."""

from __future__ import annotations

import json
import re

from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in


async def test_an_article_links_its_languages_and_describes_itself() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        cover = {"cover_image": "/pages/_media/1"}
        await create_entry_via_studio(client, token, title="Guide", slug="guide", extra=cover)
        await create_entry_via_studio(
            client, token, title="Führer", slug="guide", extra={"locale": "de"}
        )

        page = (await client.get("/articles/guide")).assert_ok()
        for text in (
            '<link rel="canonical" href="http://testserver/articles/guide">',
            'hreflang="de">Deutsch</a>',
            '<meta property="og:title" content="Guide">',
            '<meta property="og:image" content="http://testserver/pages/_media/1">',
            '<meta name="twitter:card" content="summary_large_image">',
        ):
            assert text.replace('hreflang="de">', 'hreflang="de" lang="de" dir="ltr">') in page.text
        found = re.search(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page.text)
        assert found is not None
        assert json.loads(found[1])["headline"] == "Guide"

        listing = (await client.get("/articles?locale=de")).assert_ok()
        listing.assert_see('<link rel="canonical" href="http://testserver/articles?locale=de">')
        listing.assert_see('hreflang="en"').assert_see("Deutsch</a>")
        listing.assert_see('<meta property="og:type" content="website">')
        (await client.get("/articles?q=x")).assert_ok().assert_dont_see('rel="canonical"')


async def test_a_summary_of_two_lines_is_one_line_in_the_head() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        summary = {"summary": "First line\r\nsecond\x0bline"}
        await create_entry_via_studio(client, token, title="Guide", slug="guide", extra=summary)
        page = (await client.get("/articles/guide")).assert_ok()
        page.assert_see('<meta name="description" content="First line second line">')
