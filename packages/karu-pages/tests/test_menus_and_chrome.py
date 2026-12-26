"""Tests for navigation menus, studio-edited headers/footers, per-page overrides, and caching."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
import sqlalchemy as sa
from karu import Brand, Options, Registrar, db, services_of
from karu.dates import now
from pages_app import Browser, app_options, create_user, sign_in

from karu_pages import (
    BundleError,
    ChromeSaved,
    FormSubmission,
    MenuSaved,
    MenuValidationError,
    Page,
    PageMenu,
    PagesPackage,
    SiteChrome,
    SyncedBlock,
    anyone,
    export_bundle,
    get_header,
    get_menu,
    get_site_chrome,
    import_bundle,
    render_footer,
    render_header,
    render_menu,
    restore_snapshot,
    validate_menu_items,
)
from karu_pages.chrome_cache import ChromeCache, current_chrome_generation
from karu_pages.navigation import brand_initial
from karu_pages.snapshots import create_snapshot


def _csrf(html: str) -> str:
    match = re.search(r'name="_token" value="([^"]+)"', html)
    if match:
        return match.group(1)
    meta = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert meta is not None, "CSRF token not found in HTML"
    return meta.group(1)


def _navbar_block(menu_slug: str = "main", **extra: object) -> dict[str, object]:
    return {
        "id": "blk_nav",
        "type": "navbar",
        "props": {
            "menu_slug": menu_slug,
            "brand_mode": "app",
            "cta_label": "Start free",
            "cta_url": "/signup",
            **extra,
        },
        "slots": {},
    }


def _footer_block(
    columns: list[dict[str, str]] | None = None,
    bottom_menu_slug: str = "",
    **extra: object,
) -> dict[str, object]:
    return {
        "id": "blk_foot",
        "type": "footer",
        "props": {
            "brand_mode": "app",
            "columns": columns or [],
            "bottom_menu_slug": bottom_menu_slug,
            "copyright": "© {year} {brand}.",
            **extra,
        },
        "slots": {},
    }


def test_validate_menu_items_enforces_urls_and_two_level_depth() -> None:
    items = validate_menu_items(
        [
            {
                "label": "Product",
                "kind": "url",
                "url": "/product",
                "children": [
                    {"label": "Pricing", "kind": "page", "page_slug": "pricing"},
                    {
                        "label": "Docs",
                        "kind": "url",
                        "url": "https://docs.example.com",
                        "target": "_blank",
                    },
                ],
            }
        ]
    )
    assert len(items) == 1
    assert len(items[0]["children"]) == 2
    assert items[0]["children"][1]["target"] == "_blank"

    with pytest.raises(MenuValidationError, match="URL"):
        validate_menu_items([{"label": "Bad", "kind": "url", "url": "javascript:alert(1)"}])

    with pytest.raises(MenuValidationError, match="URL"):
        validate_menu_items([{"label": "Bad", "kind": "url", "url": "//evil.example/phish"}])

    with pytest.raises(MenuValidationError, match="two levels"):
        validate_menu_items(
            [
                {
                    "label": "L1",
                    "kind": "url",
                    "url": "/l1",
                    "children": [
                        {
                            "label": "L2",
                            "kind": "url",
                            "url": "/l2",
                            "children": [{"label": "L3", "kind": "url", "url": "/l3"}],
                        }
                    ],
                }
            ]
        )

    with pytest.raises(MenuValidationError, match="URL or add dropdown"):
        validate_menu_items([{"label": "Empty", "kind": "url", "url": ""}])


async def test_menu_and_chrome_builder_crud_and_events() -> None:
    events: list[object] = []

    def _register(r: Registrar) -> None:
        r.listen(MenuSaved, lambda ev: events.append(ev))
        r.listen(ChromeSaved, lambda ev: events.append(ev))

    opts = app_options(PagesPackage(can_edit=anyone))
    opts = Options(
        env=opts.env,
        packages=opts.packages,
        users=opts.users,
        migrations=opts.migrations,
        register=_register,
    )
    async with Browser(opts) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)

        # Create a menu via form -> redirects to menu editor
        create_form = (await client.get("/builder/menus/new")).assert_ok()
        res = await client.post(
            "/builder/menus/new",
            data={"_token": _csrf(create_form.text), "name": "Main Nav", "slug": "main"},
        )
        res.assert_status(303)
        edit_url = res.headers["location"]
        edit_page = (await client.get(edit_url)).assert_ok().assert_see("Main Nav")
        token = _csrf(edit_page.text)

        menu_id = int(edit_url.rstrip("/").split("/")[-2])
        saved = await client.put(
            f"/builder/menus/{menu_id}",
            json={
                "name": "Main Navigation",
                "slug": "main",
                "locale": "en",
                "description": "Primary header links",
                "items": [
                    {"label": "About", "kind": "url", "url": "/pages/about"},
                    {
                        "label": "Resources",
                        "kind": "url",
                        "url": "",
                        "children": [{"label": "Blog", "kind": "url", "url": "/blog"}],
                    },
                ],
            },
            headers={"X-CSRF-TOKEN": token, "Accept": "application/json"},
        )
        saved.assert_ok()
        assert saved.json()["name"] == "Main Navigation"
        assert len(saved.json()["items"]) == 2

        # JSON autocomplete endpoint returns the menu
        menu_json = (
            await client.get("/builder/menus", headers={"Accept": "application/json"})
        ).assert_ok()
        assert menu_json.json()["items"][0]["slug"] == "main"

        # Create two headers; marking the second as default clears the first
        chrome_form = (await client.get("/builder/chrome/new?kind=header")).assert_ok()
        c1 = await client.post(
            "/builder/chrome/new",
            data={
                "_token": _csrf(chrome_form.text),
                "kind": "header",
                "name": "Primary Header",
                "slug": "primary",
                "is_default": "1",
                "starter": "1",
            },
        )
        c1.assert_status(303)
        h1_edit = (await client.get(c1.headers["location"])).assert_ok().assert_see("Save header")
        h1_id = int(c1.headers["location"].rstrip("/").split("/")[-2])

        c2 = await client.post(
            "/builder/chrome/new",
            data={
                "_token": _csrf(chrome_form.text),
                "kind": "header",
                "name": "Minimal Header",
                "slug": "minimal",
                "is_default": "1",
                "starter": "1",
            },
        )
        c2.assert_status(303)

        # Save h1 through Studio PUT API
        h1_saved = await client.put(
            f"/builder/chrome/{h1_id}",
            json={
                "title": "Primary Header",
                "slug": "primary",
                "locale": "en",
                "description": "Default site header",
                "is_default": True,
                "blocks": [_navbar_block("main")],
            },
            headers={"X-CSRF-TOKEN": _csrf(h1_edit.text), "Accept": "application/json"},
        )
        h1_saved.assert_ok()
        assert h1_saved.json()["is_default"] is True

        # Verify only primary is default now
        listed = (
            await client.get("/builder/chrome", headers={"Accept": "application/json"})
        ).assert_ok()
        by_slug = {item["slug"]: item for item in listed.json()["items"]}
        assert by_slug["primary"]["is_default"] is True
        assert by_slug["minimal"]["is_default"] is False

        assert any(isinstance(ev, MenuSaved) and ev.action == "updated" for ev in events)
        assert any(isinstance(ev, ChromeSaved) and ev.action == "updated" for ev in events)


async def test_per_page_flexibility_brand_inheritance_and_active_links() -> None:
    opts = app_options(PagesPackage(can_edit=anyone, mount_homepage=True))
    opts = Options(
        env=opts.env,
        packages=opts.packages,
        users=opts.users,
        migrations=opts.migrations,
        brand=Brand(
            name="Northstar",
            tagline="Ship faster.",
            logo="/static/logo-light.svg",
            logo_dark="/static/logo-dark.svg",
        ),
    )
    async with Browser(opts) as client, client.refresh_database():
        async with db.session() as session:
            session.add_all(
                [
                    PageMenu(
                        name="Main",
                        slug="main",
                        locale="en",
                        items=[
                            {
                                "id": "n1",
                                "label": "Home",
                                "kind": "page",
                                "page_slug": "home",
                                "url": "",
                                "target": "",
                                "children": [],
                            },
                            {
                                "id": "n2",
                                "label": "About",
                                "kind": "page",
                                "page_slug": "about",
                                "url": "",
                                "target": "",
                                "children": [],
                            },
                            {
                                "id": "n3",
                                "label": "Secret Draft",
                                "kind": "page",
                                "page_slug": "secret",
                                "url": "",
                                "target": "",
                                "children": [],
                            },
                        ],
                    ),
                    PageMenu(
                        name="Product",
                        slug="footer-product",
                        locale="en",
                        items=[
                            {
                                "id": "f1",
                                "label": "Pricing",
                                "kind": "url",
                                "url": "/pricing",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    ),
                    PageMenu(
                        name="Legal",
                        slug="footer-legal",
                        locale="en",
                        items=[
                            {
                                "id": "l1",
                                "label": "Privacy",
                                "kind": "url",
                                "url": "/privacy",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    ),
                    SiteChrome(
                        kind="header",
                        name="Default Header",
                        slug="default-header",
                        locale="en",
                        is_default=True,
                        blocks=[_navbar_block("main")],
                    ),
                    SiteChrome(
                        kind="header",
                        name="Docs Header",
                        slug="docs-header",
                        locale="en",
                        is_default=False,
                        blocks=[
                            _navbar_block("main", brand_mode="custom", brand_name="Northstar Docs")
                        ],
                    ),
                    SiteChrome(
                        kind="footer",
                        name="Default Footer",
                        slug="default-footer",
                        locale="en",
                        is_default=True,
                        blocks=[
                            _footer_block(
                                columns=[{"menu_slug": "footer-product", "heading": ""}],
                                bottom_menu_slug="footer-legal",
                            )
                        ],
                    ),
                    Page(
                        title="Home",
                        slug="home",
                        locale="en",
                        is_homepage=True,
                        status="published",
                        published_title="Home",
                        published_blocks=[
                            {
                                "id": "b1",
                                "type": "heading",
                                "props": {"text": "Welcome"},
                                "slots": {},
                            }
                        ],
                        blocks=[
                            {
                                "id": "b1",
                                "type": "heading",
                                "props": {"text": "Welcome"},
                                "slots": {},
                            }
                        ],
                        published_at=now(),
                    ),
                    Page(
                        title="About",
                        slug="about",
                        locale="en",
                        status="published",
                        published_title="About",
                        published_blocks=[
                            {
                                "id": "b2",
                                "type": "heading",
                                "props": {"text": "About Us"},
                                "slots": {},
                            }
                        ],
                        blocks=[
                            {
                                "id": "b2",
                                "type": "heading",
                                "props": {"text": "About Us"},
                                "slots": {},
                            }
                        ],
                        published_at=now(),
                    ),
                    Page(
                        title="Secret",
                        slug="secret",
                        locale="en",
                        status="draft",
                        blocks=[],
                    ),
                    Page(
                        title="Docs Intro",
                        slug="docs",
                        locale="en",
                        header_slug="docs-header",
                        footer_slug="",
                        status="published",
                        published_title="Docs Intro",
                        published_blocks=[
                            {"id": "b3", "type": "heading", "props": {"text": "Docs"}, "slots": {}}
                        ],
                        blocks=[
                            {"id": "b3", "type": "heading", "props": {"text": "Docs"}, "slots": {}}
                        ],
                        published_at=now(),
                    ),
                    Page(
                        title="Landing",
                        slug="landing",
                        locale="en",
                        header_slug="",
                        footer_slug="",
                        status="published",
                        published_title="Landing",
                        published_blocks=[
                            {
                                "id": "b4",
                                "type": "heading",
                                "props": {"text": "Campaign"},
                                "slots": {},
                            }
                        ],
                        blocks=[
                            {
                                "id": "b4",
                                "type": "heading",
                                "props": {"text": "Campaign"},
                                "slots": {},
                            }
                        ],
                        published_at=now(),
                    ),
                ]
            )

        # 1. Default page inherits chrome, Brand logo/tagline, omits drafts, marks active link
        about_resp = (await client.get("/pages/about")).assert_ok()
        about_resp.assert_see("kp-site-header")
        about_resp.assert_see("kp-site-footer")
        about_resp.assert_see("/static/logo-light.svg")
        about_resp.assert_see("/static/logo-dark.svg")
        about_resp.assert_see("Ship faster.")
        about_resp.assert_see("Pricing")
        about_resp.assert_see("Privacy")
        about_resp.assert_see('href="/pages/about" aria-current="page"')
        about_resp.assert_dont_see("Secret Draft")

        # Homepage link resolves to "/" and marks "/" active on homepage
        home_resp = (await client.get("/")).assert_ok()
        home_resp.assert_see('href="/" aria-current="page"')
        home_resp.assert_dont_see('href="/pages/about" aria-current="page"')

        # 2. Docs page uses custom named header and hides footer
        docs_resp = (await client.get("/pages/docs")).assert_ok()
        docs_resp.assert_see("Northstar Docs")
        docs_resp.assert_dont_see("kp-site-footer")

        # 3. Landing page hides both header and footer
        landing_resp = (await client.get("/pages/landing")).assert_ok()
        landing_resp.assert_dont_see("kp-site-header")
        landing_resp.assert_dont_see("kp-site-footer")


async def test_multilayer_chrome_cache_zero_queries_and_invalidation() -> None:
    sql_statements: list[str] = []

    def _on_query(ev: object) -> None:
        sql_statements.append(str(getattr(ev, "sql", "")))

    base = app_options(PagesPackage(can_edit=anyone, cache_ttl=300))
    opts = Options(
        env=base.env,
        packages=base.packages,
        users=base.users,
        migrations=base.migrations,
        query_listeners=(_on_query,),
    )
    async with Browser(opts) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)

        async with db.session() as session:
            menu = PageMenu(
                name="Main",
                slug="main",
                locale="en",
                items=[
                    {
                        "id": "n1",
                        "label": "Features",
                        "kind": "url",
                        "url": "/features",
                        "page_slug": "",
                        "target": "",
                        "children": [],
                    }
                ],
            )
            header = SiteChrome(
                kind="header",
                name="Main Header",
                slug="main-header",
                locale="en",
                is_default=True,
                blocks=[_navbar_block("main")],
            )
            footer = SiteChrome(
                kind="footer",
                name="Main Footer",
                slug="main-footer",
                locale="en",
                is_default=True,
                blocks=[_footer_block()],
            )
            page = Page(
                title="Blog",
                slug="blog",
                locale="en",
                status="published",
                published_title="Blog",
                published_blocks=[
                    {"id": "b1", "type": "text", "props": {"body": "Hello"}, "slots": {}}
                ],
                blocks=[{"id": "b1", "type": "text", "props": {"body": "Hello"}, "slots": {}}],
                published_at=now(),
            )
            session.add_all([menu, header, footer, page])
            await session.flush()
            menu_id, page_id = menu.id, page.id

        # Cold SSR fetch populates L1 + L2
        chrome = await get_site_chrome(current_path="/features")
        assert chrome["header"] is not None
        assert chrome["footer"] is not None
        assert "main" in chrome["menus"]
        assert 'href="/features" aria-current="page"' in chrome["header"]["html"]

        # Warm L1 hits execute ZERO SQL queries
        sql_statements.clear()
        h_html = await render_header(current_path="/other")
        f_html = await render_footer()
        m_data = await get_menu("main")
        m_html = await render_menu("main", current_path="/features")
        assert sql_statements == [], f"Expected 0 SQL queries on L1 hit, got: {sql_statements}"
        assert "Features" in str(h_html)
        assert 'aria-current="page"' not in str(h_html)
        assert 'href="/features" aria-current="page"' in str(m_html)
        assert m_data is not None and m_data["items"][0]["label"] == "Features"
        assert str(now().year) in str(f_html)

        # Clearing L1 still hits shared L2 app.cache with ZERO SQL queries
        services_of(ChromeCache).clear()
        sql_statements.clear()
        h2 = await render_header()
        assert sql_statements == [], f"Expected 0 SQL queries on L2 hit, got: {sql_statements}"
        assert "Features" in str(h2)

        # Editing normal page blocks does NOT bump chrome_gen
        gen_before = await current_chrome_generation()
        edit_page = (await client.get(f"/builder/{page_id}/edit")).assert_ok()
        (
            await client.put(
                f"/builder/{page_id}",
                json={
                    "title": "Blog",
                    "slug": "blog",
                    "locale": "en",
                    "version": 1,
                    "blocks": [
                        {"id": "b1", "type": "text", "props": {"body": "Updated body"}, "slots": {}}
                    ],
                },
                headers={"X-CSRF-TOKEN": _csrf(edit_page.text), "Accept": "application/json"},
            )
        ).assert_ok()
        assert await current_chrome_generation() == gen_before

        # Updating a menu bumps chrome_gen and refreshes both L1 and L2 immediately
        menu_edit = (await client.get(f"/builder/menus/{menu_id}/edit")).assert_ok()
        (
            await client.put(
                f"/builder/menus/{menu_id}",
                json={
                    "name": "Main",
                    "slug": "main",
                    "locale": "en",
                    "items": [{"label": "Pricing", "kind": "url", "url": "/pricing"}],
                },
                headers={"X-CSRF-TOKEN": _csrf(menu_edit.text), "Accept": "application/json"},
            )
        ).assert_ok()
        assert await current_chrome_generation() != gen_before
        refreshed = await render_header()
        assert "Pricing" in str(refreshed)
        assert "Features" not in str(refreshed)

        # Flushing app.cache (like `cache:clear`) invalidates L1 cleanly too
        async with db.session() as session:
            db_menu = await session.get(PageMenu, menu_id)
            assert db_menu is not None
            db_menu.items = [
                {
                    "id": "n9",
                    "label": "After Flush",
                    "kind": "url",
                    "url": "/flushed",
                    "page_slug": "",
                    "target": "",
                    "children": [],
                }
            ]
        await client.app.cache.flush()
        after_flush = await render_header()
        assert "After Flush" in str(after_flush)

        # Time travel across year rollover updates footer {year} cleanly
        initial_year = now().year
        client.travel(timedelta(days=740))
        expected_year = now().year
        assert expected_year > initial_year
        future_footer = await render_footer()
        assert str(expected_year) in str(future_footer)


async def test_page_publish_invalidates_page_linked_menus_and_footer_form_is_uncached() -> None:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client)
        await sign_in(client)

        async with db.session() as session:
            draft_page = Page(title="Launch", slug="launch", locale="en", status="draft", blocks=[])
            menu = PageMenu(
                name="Main",
                slug="main",
                locale="en",
                items=[
                    {
                        "id": "p1",
                        "label": "Launch",
                        "kind": "page",
                        "page_slug": "launch",
                        "url": "",
                        "target": "",
                        "children": [],
                    }
                ],
            )
            header = SiteChrome(
                kind="header",
                name="Main Header",
                slug="main-header",
                locale="en",
                is_default=True,
                blocks=[_navbar_block("main")],
            )
            footer = SiteChrome(
                kind="footer",
                name="Form Footer",
                slug="form-footer",
                locale="en",
                is_default=True,
                blocks=[
                    {
                        "id": "blk_f",
                        "type": "form",
                        "props": {
                            "heading": "Newsletter",
                            "description": "",
                            "submit_label": "Join",
                            "success_message": "Done",
                            "fields": [
                                {
                                    "name": "email",
                                    "label": "Email",
                                    "kind": "email",
                                    "required": True,
                                }
                            ],
                        },
                        "slots": {},
                    }
                ],
            )
            live = Page(
                title="Home",
                slug="home",
                locale="en",
                status="published",
                published_title="Home",
                published_blocks=[],
                blocks=[],
                published_at=now(),
            )
            session.add_all([draft_page, menu, header, footer, live])
            await session.flush()
            draft_id = draft_page.id

        # Draft page is omitted from live menu
        before = (await client.get("/pages/home")).assert_ok()
        before.assert_dont_see("Launch")

        # Invalid footer form submission re-renders uncached with typed value preserved
        bad_resp = await client.post(
            "/pages/_forms/blk_f/home",
            data={"email": "not-an-email"},
            headers={"Origin": "http://localhost"},
        )
        bad_resp.assert_status(422)
        assert bad_resp.headers.get("cache-control") == "private, no-store"
        bad_resp.assert_see("not-an-email")

        # Valid footer form submission succeeds and records a FormSubmission row
        sub_resp = await client.post(
            "/pages/_forms/blk_f/home",
            data={"email": "footer@example.com"},
            headers={"Accept": "application/json", "Origin": "http://localhost"},
        )
        sub_resp.assert_status(201)
        async with db.session(read_only=True) as session:
            subs = list((await session.scalars(sa.select(FormSubmission))).all())
        assert len(subs) == 1
        assert subs[0].form_id == "blk_f"
        assert subs[0].data == {"email": "footer@example.com"}

        # Publish the draft page -> menu cache invalidates and Launch link appears
        edit_page = (await client.get(f"/builder/{draft_id}/edit")).assert_ok()
        (
            await client.post(
                f"/builder/{draft_id}/publish",
                headers={"X-CSRF-TOKEN": _csrf(edit_page.text), "Accept": "application/json"},
            )
        ).assert_ok()

        after = (await client.get("/pages/home")).assert_ok()
        after.assert_see("Launch")
        after.assert_see("/pages/launch")


async def test_snapshot_restore_and_sync_bundle_preserve_menus_and_chrome() -> None:
    async with Browser(app_options(PagesPackage(can_edit=anyone))) as src, src.refresh_database():
        async with db.session() as session:
            session.add_all(
                [
                    PageMenu(
                        name="Main",
                        slug="main",
                        locale="en",
                        items=[
                            {
                                "id": "n1",
                                "label": "Home",
                                "kind": "url",
                                "url": "/",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    ),
                    SiteChrome(
                        kind="header",
                        name="Main Header",
                        slug="main-header",
                        locale="en",
                        is_default=True,
                        blocks=[_navbar_block("main")],
                    ),
                    Page(
                        title="Custom",
                        slug="custom",
                        locale="en",
                        header_slug="main-header",
                        footer_slug="",
                        status="published",
                        published_title="Custom",
                        published_blocks=[],
                        blocks=[],
                        published_at=now(),
                    ),
                ]
            )
            await session.flush()
            page_row = (await session.scalars(sa.select(Page).where(Page.slug == "custom"))).one()
            page_id = page_row.id

        # Snapshot preserves header_slug & footer_slug across edits and restore
        snap = await create_snapshot(page_id, note="With custom header")
        async with db.session() as session:
            row = await session.get(Page, page_id)
            assert row is not None
            row.header_slug = ""
            row.footer_slug = "other"
        restored, _ = await restore_snapshot(snap.id)
        assert restored.header_slug == "main-header"
        assert restored.footer_slug == ""

        # Export bundle includes menus, chrome, and page header_slug/footer_slug
        bundle = await export_bundle()
        assert len(bundle.get("menus", [])) == 1
        assert len(bundle.get("chrome", [])) == 1
        assert bundle["pages"][0]["header_slug"] == "main-header"
        assert bundle["pages"][0]["footer_slug"] == ""

    # Import into a fresh environment restores everything cleanly
    async with Browser(app_options(PagesPackage(can_edit=anyone))) as dst, dst.refresh_database():
        report = await import_bundle(bundle)
        assert report.created == ("custom",)
        header = await get_header("main-header")
        assert header is not None and header["is_default"] is True
        menu = await get_menu("main")
        assert menu is not None and menu["items"][0]["label"] == "Home"
        resp = (await dst.get("/pages/custom")).assert_ok()
        resp.assert_see("kp-site-header").assert_dont_see("kp-site-footer")


async def test_chrome_optimistic_lock_cache_bypass_and_app_isolation() -> None:
    # 1. Optimistic lock 409 conflict + cache_ttl=0 bypass
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, cache_ttl=0))) as client,
        client.refresh_database(),
    ):
        await create_user(client)
        await sign_in(client)
        async with db.session() as session:
            header = SiteChrome(
                kind="header",
                name="Primary",
                slug="primary",
                locale="en",
                is_default=True,
                blocks=[_navbar_block("main")],
            )
            session.add(header)
            await session.flush()
            hid = header.id

        edit_page = (await client.get(f"/builder/chrome/{hid}/edit")).assert_ok()
        token = _csrf(edit_page.text)
        conflict = await client.put(
            f"/builder/chrome/{hid}",
            json={
                "title": "Primary",
                "slug": "primary",
                "locale": "en",
                "is_default": True,
                "version": "stale-version-000",
                "blocks": [_navbar_block("main")],
            },
            headers={"X-CSRF-TOKEN": token, "Accept": "application/json"},
        )
        conflict.assert_status(409)

        # With cache_ttl=0, direct DB mutation is visible immediately without cache bump
        first = await get_header()
        assert first is not None and first["name"] == "Primary"
        async with db.session() as session:
            row = await session.get(SiteChrome, hid)
            assert row is not None
            row.name = "Live Updated"
        second = await get_header()
        assert second is not None and second["name"] == "Live Updated"

    # 2. Two concurrent App instances keep completely isolated ChromeCache L1 state
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, cache_ttl=300))) as app_a,
        app_a.refresh_database(),
        Browser(app_options(PagesPackage(can_edit=anyone, cache_ttl=300))) as app_b,
        app_b.refresh_database(),
    ):
        async with app_a.app.scope():
            async with db.session() as session:
                session.add(
                    PageMenu(
                        name="Alpha",
                        slug="main",
                        locale="en",
                        items=[
                            {
                                "id": "a1",
                                "label": "Alpha Link",
                                "kind": "url",
                                "url": "/alpha",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    )
                )
            menu_a = await get_menu("main")
            assert menu_a is not None and menu_a["items"][0]["label"] == "Alpha Link"

        async with app_b.app.scope():
            async with db.session() as session:
                session.add(
                    PageMenu(
                        name="Beta",
                        slug="main",
                        locale="en",
                        items=[
                            {
                                "id": "b1",
                                "label": "Beta Link",
                                "kind": "url",
                                "url": "/beta",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    )
                )
            menu_b = await get_menu("main")
            assert menu_b is not None and menu_b["items"][0]["label"] == "Beta Link"

        async with app_a.app.scope():
            menu_a_again = await get_menu("main")
            assert menu_a_again is not None and menu_a_again["items"][0]["label"] == "Alpha Link"


async def test_review_regressions_homepage_takeover_brand_escaping_and_bundle_validation() -> None:
    assert brand_initial("& Co") == "&"

    base = app_options(PagesPackage(can_edit=anyone, mount_homepage=True, cache_ttl=300))
    opts = Options(
        env=base.env,
        packages=base.packages,
        users=base.users,
        migrations=base.migrations,
        brand=Brand(name="& Co", tagline="Crafted."),
    )
    async with Browser(opts) as client, client.refresh_database():
        await create_user(client)
        await sign_in(client)
        async with db.session() as session:
            live_home = Page(
                title="Home v1",
                slug="home-v1",
                locale="en",
                is_homepage=True,
                status="published",
                published_title="Home v1",
                published_blocks=[],
                blocks=[],
                published_at=now(),
            )
            draft_home = Page(
                title="Home v2",
                slug="home-v2",
                locale="en",
                is_homepage=False,
                status="draft",
                blocks=[],
            )
            menu = PageMenu(
                name="Main",
                slug="main",
                locale="en",
                items=[
                    {
                        "id": "n1",
                        "label": "Start",
                        "kind": "page",
                        "page_slug": "home-v1",
                        "url": "",
                        "target": "",
                        "children": [
                            {
                                "id": "c1",
                                "label": "Guide",
                                "kind": "url",
                                "url": "/guide",
                                "page_slug": "",
                                "target": "",
                            }
                        ],
                    }
                ],
            )
            header = SiteChrome(
                kind="header",
                name="Default Header",
                slug="default-header",
                locale="en",
                is_default=True,
                blocks=[_navbar_block("main")],
            )
            session.add_all([live_home, draft_home, menu, header])
            await session.flush()
            draft_id = draft_home.id

        # Monogram is escaped once (not double-escaped) and homepage link resolves to '/'
        rendered_header = str(await render_header())
        assert '<span class="kp-brand-mark" aria-hidden="true">&amp;</span>' in rendered_header
        assert "&amp;amp;" not in rendered_header
        assert 'href="/"' in rendered_header

        # Footer variant of render_menu also renders dropdown child links
        footer_menu_html = str(await render_menu("main", variant="footer"))
        assert "Guide" in footer_menu_html
        assert 'href="/guide"' in footer_menu_html

        # Draft page taking over is_homepage invalidates chrome cache so home-v1 updates URL
        gen_before = await current_chrome_generation()
        edit_draft = (await client.get(f"/builder/{draft_id}/edit")).assert_ok()
        (
            await client.put(
                f"/builder/{draft_id}",
                json={
                    "title": "Home v2",
                    "slug": "home-v2",
                    "locale": "en",
                    "is_homepage": True,
                    "version": 1,
                    "blocks": [],
                },
                headers={"X-CSRF-TOKEN": _csrf(edit_draft.text), "Accept": "application/json"},
            )
        ).assert_ok()
        assert await current_chrome_generation() != gen_before
        updated_menu = await get_menu("main")
        assert updated_menu is not None
        assert updated_menu["items"][0]["href"] == "/pages/home-v1"

        # Bundle validation rejects duplicate defaults and falsy non-list blocks
        with pytest.raises(BundleError) as dup_exc:
            await import_bundle(
                {
                    "format": "karu-pages",
                    "version": 1,
                    "pages": [],
                    "chrome": [
                        {
                            "kind": "header",
                            "slug": "h1",
                            "locale": "en",
                            "name": "H1",
                            "is_default": True,
                            "blocks": [],
                        },
                        {
                            "kind": "header",
                            "slug": "h2",
                            "locale": "en",
                            "name": "H2",
                            "is_default": True,
                            "blocks": [],
                        },
                    ],
                }
            )
        assert any("multiple default header" in err for err in dup_exc.value.errors)

        with pytest.raises(BundleError) as blocks_exc:
            await import_bundle(
                {
                    "format": "karu-pages",
                    "version": 1,
                    "pages": [],
                    "chrome": [
                        {
                            "kind": "header",
                            "slug": "h3",
                            "locale": "en",
                            "name": "H3",
                            "is_default": False,
                            "blocks": {},
                        }
                    ],
                }
            )
        assert any("list" in err.lower() for err in blocks_exc.value.errors)


async def test_synced_section_fallback_uncacheable_chrome_and_draft_import_safety() -> None:
    from karu_pages import BlockContext, Component, SyncedBlock

    ticks = [0]

    def _render_ticker(ctx: BlockContext) -> str:
        del ctx
        ticks[0] += 1
        return f'<span class="kp-live-tick">tick-{ticks[0]}</span>'

    ticker = Component(
        type="live-ticker",
        label="Live Ticker",
        category="Navigation",
        render=_render_ticker,
        cache=False,
    )

    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, components=(ticker,)))) as client,
        client.refresh_database(),
    ):
        async with db.session() as session:
            session.add_all(
                [
                    SyncedBlock(
                        name="Site header",
                        slug="site-header",
                        blocks=[
                            {"id": "h1", "type": "heading", "props": {"text": "Fallback Header"}}
                        ],
                    ),
                    Page(
                        title="Default Page",
                        slug="def",
                        locale="en",
                        status="published",
                        published_title="Default Page",
                        published_blocks=[],
                        blocks=[],
                        published_at=now(),
                    ),
                    Page(
                        title="Hidden Header Page",
                        slug="hidden",
                        locale="en",
                        header_slug="",
                        status="published",
                        published_title="Hidden Header Page",
                        published_blocks=[],
                        blocks=[],
                        published_at=now(),
                    ),
                ]
            )

        # 1. SyncedBlock("site-header") acts as fallback default and is accessible via SSR helpers
        hdr = await get_header()
        assert hdr is not None and hdr["source"] == "synced_block"
        assert "Fallback Header" in hdr["html"]
        (await client.get("/pages/def")).assert_ok().assert_see("Fallback Header")
        # Per-page header_slug="" hides even a #287 synced-section header
        (await client.get("/pages/hidden")).assert_ok().assert_dont_see("Fallback Header")

        # 2. Draft bundle import does NOT install a live default SiteChrome header
        await import_bundle(
            {
                "format": "karu-pages",
                "version": 2,
                "pages": [],
                "chrome": [
                    {
                        "kind": "header",
                        "slug": "staged-hdr",
                        "locale": "en",
                        "name": "Staged Header",
                        "is_default": True,
                        "blocks": [],
                    }
                ],
            },
            status_policy="draft",
        )
        hdr_after_draft = await get_header()
        assert hdr_after_draft is not None and hdr_after_draft["source"] == "synced_block"

        # 3. Default SiteChrome with a cacheable=False component overrides fallback & stays dynamic
        async with db.session() as session:
            session.add(
                SiteChrome(
                    kind="header",
                    name="Dynamic Header",
                    slug="dynamic-header",
                    locale="en",
                    is_default=True,
                    blocks=[{"id": "t1", "type": "live-ticker", "props": {}, "slots": {}}],
                )
            )
        from karu_pages.chrome_cache import bump_chrome_cache_generation

        await bump_chrome_cache_generation()

        first = (await client.get("/pages/def")).assert_ok()
        first.assert_see("tick-1").assert_dont_see("Fallback Header")
        assert "no-cache" in (first.headers.get("cache-control") or "")
        second = (await client.get("/pages/def")).assert_ok()
        second.assert_see("tick-2")


async def test_post_rebase_review_regressions() -> None:
    from karu_pages import SyncedBlock

    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        async with db.session() as session:
            session.add_all(
                [
                    PageMenu(
                        name="Main",
                        slug="main",
                        locale="en",
                        items=[
                            {
                                "id": "m1",
                                "label": "About ES",
                                "kind": "url",
                                "url": "/pages/about?locale=es",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            },
                            {
                                "id": "m2",
                                "label": "About FR",
                                "kind": "url",
                                "url": "/pages/about?locale=fr",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            },
                            {
                                "id": "m3",
                                "label": "Books",
                                "kind": "url",
                                "url": "/products?a=1&b=2",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            },
                            {
                                "id": "m4",
                                "label": "Music",
                                "kind": "url",
                                "url": "/products?a=1&b=3",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            },
                        ],
                    ),
                    PageMenu(
                        name="Legal",
                        slug="legal",
                        locale="en",
                        items=[
                            {
                                "id": "l1",
                                "label": "Terms",
                                "kind": "url",
                                "url": "/terms",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    ),
                    SiteChrome(
                        kind="header",
                        name="Prod Header",
                        slug="prod-header",
                        locale="en",
                        is_default=True,
                        blocks=[_navbar_block("main")],
                    ),
                    SiteChrome(
                        kind="footer",
                        name="Form Footer",
                        slug="form-footer",
                        locale="en",
                        is_default=True,
                        blocks=[
                            {
                                "id": "blk_f",
                                "type": "form",
                                "props": {
                                    "heading": "Join",
                                    "description": "",
                                    "submit_label": "Send",
                                    "success_message": "Ok",
                                    "fields": [
                                        {
                                            "name": "email",
                                            "label": "Email",
                                            "kind": "email",
                                            "required": True,
                                        }
                                    ],
                                },
                                "slots": {},
                            }
                        ],
                    ),
                    SyncedBlock(
                        name="ES Header",
                        slug="site-header-es",
                        blocks=[
                            {"id": "esh", "type": "heading", "props": {"text": "Hola Header"}},
                            _navbar_block("legal"),
                        ],
                    ),
                    Page(
                        title="About",
                        slug="about",
                        locale="en",
                        status="published",
                        published_title="About",
                        published_blocks=[],
                        blocks=[],
                        published_at=now(),
                    ),
                    Page(
                        title="Pricing",
                        slug="pricing",
                        locale="en",
                        status="published",
                        published_title="Pricing",
                        published_blocks=[],
                        blocks=[],
                        published_at=now(),
                    ),
                    Page(
                        title="Acerca",
                        slug="acerca",
                        locale="es",
                        status="published",
                        published_title="Acerca",
                        published_blocks=[],
                        blocks=[],
                        published_at=now(),
                    ),
                ]
            )

        # 1. Cold footer SSR render (no page slug) must NOT poison page form actions with action="#"
        await render_footer()
        about_resp = (await client.get("/pages/about")).assert_ok()
        pricing_resp = (await client.get("/pages/pricing")).assert_ok()
        about_resp.assert_see('action="/pages/_forms/blk_f/about?locale=en"')
        pricing_resp.assert_see('action="/pages/_forms/blk_f/pricing?locale=en"')
        pricing_resp.assert_dont_see('action="/pages/_forms/blk_f/about')

        # 2. Exact-locale #287 SyncedBlock beats default-locale SiteChrome; others fall back
        es_hdr = await get_header(locale="es")
        assert es_hdr is not None and es_hdr["source"] == "synced_block"
        assert "Hola Header" in es_hdr["html"]
        fr_hdr = await get_header(locale="fr")
        assert fr_hdr is not None and fr_hdr["source"] == "chrome"
        assert fr_hdr["slug"] == "prod-header"

        # 3. Query-string and multi-locale active link matching avoids false positives
        q_html = str(await render_menu("main", current_path="/products?a=1&b=2"))
        assert 'href="/products?a=1&amp;b=2" aria-current="page"' in q_html
        assert 'href="/products?a=1&amp;b=3" aria-current="page"' not in q_html
        es_nav = str(await render_menu("main", current_path="/pages/about?locale=es"))
        assert 'href="/pages/about?locale=es" aria-current="page"' in es_nav
        assert 'href="/pages/about?locale=fr" aria-current="page"' not in es_nav

        # 4. Partial export includes default-locale fallback chrome AND menus inside synced blocks
        partial = await export_bundle(slugs=["acerca"])
        assert any(c["slug"] == "prod-header" for c in partial["chrome"])
        assert any(m["slug"] == "legal" for m in partial["menus"])

        # 5. create_only never steals live default chrome; draft import never creates live menus
        await import_bundle(
            {
                "format": "karu-pages",
                "version": 2,
                "pages": [],
                "chrome": [
                    {
                        "kind": "header",
                        "slug": "challenger",
                        "locale": "en",
                        "name": "Challenger",
                        "is_default": True,
                        "blocks": [],
                    }
                ],
            },
            mode="create_only",
        )
        en_hdr = await get_header(locale="en")
        assert en_hdr is not None and en_hdr["slug"] == "prod-header"

        await import_bundle(
            {
                "format": "karu-pages",
                "version": 2,
                "pages": [],
                "menus": [
                    {
                        "slug": "draft-only-menu",
                        "locale": "en",
                        "name": "Draft Menu",
                        "items": [],
                    }
                ],
            },
            status_policy="draft",
        )
        assert await get_menu("draft-only-menu") is None


async def test_menu_and_section_lists_say_how_many_pages_there_are() -> None:
    """The editor's pickers read every page, so that nothing is left out of them."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone, per_page=1))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="ada@example.com")
        await sign_in(client, email="ada@example.com")
        async with db.session() as session:
            for name in ("one", "two"):
                session.add(PageMenu(name=name, slug=name))
                session.add(SyncedBlock(name=name, slug=name))

        for url in ("/builder/menus", "/builder/synced-blocks"):
            accept = {"Accept": "application/json"}
            first = (await client.get(url, headers=accept)).json()
            assert (first["last_page"], len(first["items"])) == (2, 1)
            second = (await client.get(f"{url}?page=2", headers=accept)).json()
            assert [item["slug"] for item in second["items"]] != [first["items"][0]["slug"]]
