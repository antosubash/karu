"""Pages at addresses in every script."""

from __future__ import annotations

from urllib.parse import quote

from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

from karu_pages import PagesPackage, anyone, normalize_slug
from karu_pages.blocks import is_valid_slug
from karu_pages.navigation import mark_active_links


def test_slugs_keep_other_scripts() -> None:
    assert normalize_slug("من نحن") == "من-نحن"
    assert normalize_slug("Docs/हिन्दी पाठ") == "docs/हिन्दी-पाठ"
    assert is_valid_slug("من-نحن")
    for refused in ("From Here", "a--b", "-a", "a\u200fb", "a/../b", "a?b"):
        assert not is_valid_slug(refused), refused


async def test_a_page_in_arabic_is_served_listed_renamed_and_exported() -> None:
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        form = (await client.get("/builder/new")).text
        token = form.split('name="_token" value="')[1].split('"')[0]
        created = await client.post(
            "/builder/new", data={"_token": token, "title": "من نحن", "preset": "blank"}
        )
        created.assert_status(303)
        page_id = created.headers["location"].rstrip("/").split("/")[-2]
        csrf = extract_meta_csrf((await client.get(f"/builder/{page_id}/edit")).text)
        headers = {"X-CSRF-Token": csrf, "Accept": "application/json"}
        (await client.post(f"/builder/{page_id}/publish", json={}, headers=headers)).assert_ok()

        address = f"/pages/{quote('من-نحن')}"
        (await client.get(address)).assert_ok().assert_see("من نحن")
        (await client.get("/pages/sitemap.xml")).assert_ok().assert_see(quote("من-نحن"))
        exported = (await client.get(f"/builder/{page_id}/export")).assert_ok()
        assert quote("من-نحن") in exported.headers["content-disposition"]

        renamed = await client.put(f"/builder/{page_id}", json={"slug": "عنا"}, headers=headers)
        renamed.assert_ok()
        (await client.get(address)).assert_redirect(f"/pages/{quote('عنا')}", status=301)


def test_a_menu_marks_the_page_in_any_script_as_current() -> None:
    link = f'<li><a href="/pages/{quote("東京")}">t</a></li>'
    assert 'aria-current="page"' in mark_active_links(link, "/pages/東京")
