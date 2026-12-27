"""A published page tells its own language, to the browser and to its blocks."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from karu import db
from karu.testing import TestClient
from markupsafe import Markup
from pages_app import Browser, app_options, create_user, sign_in

from karu_pages import BlockContext, Component, Page, PagesPackage, SiteChrome, anyone

_HEADING = {"id": "h1", "type": "heading", "props": {"text": "Hello", "level": "h1"}}


def _language(ctx: BlockContext) -> Markup:
    return Markup("<p>language:{}</p>").format(ctx.locale)


_LANGUAGE = Component(type="language", label="Language", render=_language)


async def _publish(client: TestClient, *, locale: str, blocks: list[Any]) -> None:

    async with client.app.db.session() as session:
        session.add(
            Page(
                title="Welcome",
                slug=f"welcome-{locale}",
                locale=locale,
                status="published",
                blocks=blocks,
                published_blocks=blocks,
            )
        )


async def test_the_direction_is_the_one_of_the_page_not_of_the_visitor() -> None:
    async with Browser(app_options(PagesPackage())) as client, client.refresh_database():
        await _publish(client, locale="en", blocks=[_HEADING])
        await _publish(client, locale="ar", blocks=[_HEADING])

        arabic = {"accept-language": "ar"}
        english = await client.get("/pages/welcome-en?locale=en", headers=arabic)
        english.assert_ok().assert_see('<html lang="en" dir="ltr">')
        right_to_left = await client.get("/pages/welcome-ar?locale=ar")
        right_to_left.assert_ok().assert_see('<html lang="ar" dir="rtl">')


async def test_a_block_is_told_the_language_of_its_page() -> None:
    package = PagesPackage(can_edit=anyone, components=(_LANGUAGE,))
    block = {"id": "l1", "type": "language"}
    async with Browser(app_options(package)) as client, client.refresh_database():
        await _publish(client, locale="ar", blocks=[block])
        shown = await client.get("/pages/welcome-ar?locale=ar")
        shown.assert_ok().assert_see("language:ar")

        # The canvas of the editor is told the language of the page being edited.
        await create_user(client)
        await sign_in(client)
        session = await client.get("/builder/session", headers={"accept": "application/json"})
        token = {"x-csrf-token": session.json()["csrf_token"]}
        tree = await client.post(
            "/builder/render", json={"blocks": [block], "locale": "ar"}, headers=token
        )
        assert "language:ar" in tree.json()["html"]
        single = await client.post(
            "/builder/render-block", json={"block": block, "locale": "ar"}, headers=token
        )
        assert "language:ar" in single.json()["html"]


async def test_a_page_with_an_uncached_block_is_rendered_again() -> None:
    posts = ["First post"]

    def latest(ctx: BlockContext) -> Markup:
        return Markup("<p>{}</p>").format(posts[-1])

    package = PagesPackage(
        components=(Component(type="latest", label="Latest", render=latest, cache=False),)
    )
    async with Browser(app_options(package)) as client, client.refresh_database():
        await _publish(client, locale="en", blocks=[{"id": "p1", "type": "latest"}])
        first = await client.get("/pages/welcome-en")
        first.assert_ok().assert_see("First post")
        assert "no-cache" in first.headers["cache-control"]

        posts.append("Second post")
        (await client.get("/pages/welcome-en")).assert_ok().assert_see("Second post")


async def test_the_editor_opens_with_the_language_of_the_page() -> None:
    package = PagesPackage(can_edit=anyone, components=(_LANGUAGE,))
    async with Browser(app_options(package)) as client, client.refresh_database():
        await _publish(client, locale="ar", blocks=[{"id": "l1", "type": "language"}])
        await create_user(client)
        await sign_in(client)
        async with client.app.db.session(read_only=True) as session:
            page = (await session.scalars(sa.select(Page))).one()

        (await client.get(f"/builder/{page.id}/edit")).assert_ok().assert_see("language:ar")


async def test_a_new_block_gets_its_texts_in_the_language_of_the_page(tmp_path: Path) -> None:
    # The app offers Arabic; the texts themselves are the package's.
    folder = tmp_path / "ar" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n'
    (folder / "messages.po").write_text(header, encoding="utf-8")
    options = replace(app_options(PagesPackage(can_edit=anyone)), locales_path=str(tmp_path))
    async with (
        Browser(options) as client,
        client.refresh_database(),
        client.app.scope(),
    ):
        client.acting_as(await create_user(client))
        async with db.session() as session:
            page = Page(title="Home", slug="home", locale="ar", blocks=[])
            session.add(page)

        editor = (await client.get(f"/builder/{page.id}/edit")).text

        data = json.loads(editor.split('id="kp-bootstrap">', 1)[1].split("</script>", 1)[0])
        arabic = data["defaults"]["form"]
        assert arabic["props"]["heading"] == "تواصل معنا"
        # A field's key stays, and its label is in the page's language.
        assert arabic["props"]["fields"][0]["name"] == "name"
        assert arabic["props"]["fields"][0]["label"] == "الاسم"
        assert arabic["items"]["fields"]["label"] == "حقل"
        # The palette stays in the editor's language.
        form = next(c for c in data["components"] if c["type"] == "form")
        assert form["label"] == "Contact form"

        # When the page's language is changed in the editor, the server answers for that one:
        # a regional language gets its parent's texts, and one the app lacks gets no other.
        token = editor.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]
        for locale, heading in (("ar-EG", "تواصل معنا"), ("fr", "Get in touch")):
            drawn = await client.post(
                "/builder/render",
                json={"blocks": [], "locale": locale},
                headers={"x-csrf-token": token},
            )
            drawn.assert_ok()
            assert drawn.json()["defaults"]["form"]["props"]["heading"] == heading


async def test_a_page_links_its_published_languages() -> None:
    options = app_options(
        PagesPackage(can_edit=anyone, mount_homepage=True), APP_URL="http://testserver"
    )
    async with TestClient(options) as client, client.refresh_database(), client.app.scope():
        switcher = [{"id": "l", "type": "languages", "props": {}}]
        async with db.session() as session:
            session.add(Page(title="About", slug="about", status="published", blocks=switcher))
            session.add(Page(title="Draft", slug="about", locale="de", blocks=switcher))
            session.add(
                Page(
                    title="Home",
                    slug="home",
                    status="published",
                    is_homepage=True,
                    blocks=switcher,
                )
            )
            session.add(
                Page(
                    title="Start",
                    slug="start",
                    locale="de",
                    status="published",
                    is_homepage=True,
                    blocks=switcher,
                )
            )

        # A draft is not a version, so there is nothing to link.
        alone = (await client.get("/pages/about")).text
        assert "hreflang" not in alone
        assert "Languages" not in alone

        home = (await client.get("/?locale=de")).text
        assert '<link rel="alternate" hreflang="en" href="http://testserver/">' in home
        assert '<link rel="alternate" hreflang="de" href="http://testserver/?locale=de">' in home
        # The default language is named too, or the browser's language would win.
        assert 'href="/?locale=en"' in home
        assert ">Deutsch</a>" in home


async def test_language_links_in_the_site_header_belong_to_the_page_shown() -> None:
    options = app_options(PagesPackage(can_edit=anyone))
    async with TestClient(options) as client, client.refresh_database(), client.app.scope():
        async with db.session() as session:
            switcher = [{"id": "l", "type": "languages", "props": {}}]
            session.add(
                SiteChrome(
                    name="Header",
                    slug="site-header",
                    kind="header",
                    blocks=switcher,
                    is_default=True,
                )
            )
            for slug in ("one", "two"):
                for locale in ("en", "de"):
                    session.add(
                        Page(title=slug, slug=slug, locale=locale, status="published", blocks=[])
                    )

        # The header is cached and shared, but not these links.
        for slug, other in (("one", "two"), ("two", "one")):
            html = (await client.get(f"/pages/{slug}")).text
            assert f"/pages/{slug}?locale=de" in html
            assert f"/pages/{other}" not in html


async def test_a_page_not_marked_as_homepage_is_no_version_of_one() -> None:
    options = app_options(PagesPackage(can_edit=anyone, mount_homepage=True))
    async with TestClient(options) as client, client.refresh_database(), client.app.scope():
        async with db.session() as session:
            for locale, is_homepage in (("en", True), ("de", False)):
                session.add(
                    Page(
                        title="Home",
                        slug="home",
                        locale=locale,
                        status="published",
                        is_homepage=is_homepage,
                        blocks=[],
                    )
                )

        # Neither side names the other: search engines ignore a link that isn't returned.
        assert "hreflang" not in (await client.get("/")).text
        assert "hreflang" not in (await client.get("/pages/home?locale=de")).text
