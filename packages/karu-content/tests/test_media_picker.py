"""The studio's way to the page builder's media library."""

from __future__ import annotations

from dataclasses import replace

from content_app import Browser, app_options, create_user, sign_in
from karu_pages import PagesPackage

from karu_content import ContentPackage, anyone, render_markdown, strip_markdown


async def test_the_editor_screens_offer_the_media_library() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        for address in ("/content-studio/entries/new", "/content-studio/issues/new"):
            (await client.get(address)).assert_ok().assert_see("data-kc-media-open").assert_see(
                "media_picker.js"
            )
        (await client.get("/builder/media", headers={"Accept": "application/json"})).assert_ok()


async def test_no_media_library_when_readers_could_not_see_its_pictures() -> None:
    options = app_options(ContentPackage(can_edit=anyone))
    packages = (PagesPackage(can_edit=anyone, public_path=None), *options.packages)
    async with Browser(replace(options, packages=packages)) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        page = (await client.get("/content-studio/entries/new")).assert_ok()
        assert "data-kc-media" not in page.text


async def test_a_mail_gets_full_addresses() -> None:
    async with Browser(app_options()) as client, client.refresh_database(), client.app.scope():
        html = render_markdown("![a](/a.png) [b](/c)", absolute=True)
        plain = strip_markdown("[b](/c)", absolute=True)
    assert 'src="http://testserver/a.png"' in html and "max-width:100%" in html
    assert 'href="http://testserver/c"' in html
    assert plain == "b (http://testserver/c)"
