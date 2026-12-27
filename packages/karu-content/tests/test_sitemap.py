"""Search engines find the articles in the page builder's sitemap."""

from __future__ import annotations

from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in


async def test_the_sitemap_lists_published_entries_and_their_lists() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        await create_entry_via_studio(client, token, title="Guide", slug="guide")
        await create_entry_via_studio(
            client, token, title="Führer", slug="guide", extra={"locale": "de"}
        )
        await create_entry_via_studio(client, token, title="Secret", slug="secret", publish=False)

        sitemap = (await client.get("/pages/sitemap.xml")).assert_ok()
        for path in ("/articles", "/articles/guide", "/articles/guide?locale=de"):
            sitemap.assert_see(f"<loc>http://testserver{path}</loc>")
        sitemap.assert_dont_see("secret").assert_dont_see("/news")
