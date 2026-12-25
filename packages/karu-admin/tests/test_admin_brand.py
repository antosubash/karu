"""Tests for karu-admin branding inheritance, override, strict CSP, and mobile-first markup."""

from __future__ import annotations

from dataclasses import replace

from admin_app import Browser, User, app_options, signed_in
from karu.brand import Brand, ColorPair, ThemeTokens

from karu_admin import AdminPackage, Resource, anyone


async def test_panel_inherits_app_brand_and_mobile_first_markup() -> None:
    app_brand = Brand(
        name="Northstar",
        logo="/static/northstar-light.svg",
        logo_dark="/static/northstar-dark.svg",
        favicon="/static/northstar-icon.svg",
        tokens=ThemeTokens(accent=ColorPair("#0f766e", "#2dd4bf")),
    )
    panel = AdminPackage(resources=(Resource(User),), can_enter=anyone)
    opts = replace(app_options(panel), brand=app_brand)

    async with Browser(opts) as client:
        login = await client.get("/admin/login")
        login.assert_ok()
        login.assert_see("viewport-fit=cover")
        login.assert_see(client.app.theme_stylesheet.url)
        login.assert_see('href="/static/northstar-icon.svg"')
        login.assert_see('src="/static/northstar-light.svg"')
        login.assert_see('src="/static/northstar-dark.svg"')
        login.assert_see("Northstar")
        assert "default-src 'self'" in login.headers["content-security-policy"]
        assert "'unsafe-inline'" not in login.headers["content-security-policy"]

    async with signed_in(opts) as client:
        dashboard = await client.get("/admin")
        dashboard.assert_ok()
        dashboard.assert_see('popovertarget="admin-nav"')
        dashboard.assert_see('id="admin-nav" class="menu" popover')
        dashboard.assert_see('src="/static/northstar-light.svg"')

        records = await client.get("/admin/data/users")
        records.assert_ok()
        records.assert_see('<td class="open">')
        records.assert_see('data-label="Email"')


async def test_panel_brand_override_serves_its_own_theme_stylesheet() -> None:
    app_brand = Brand(name="Storefront", tokens=ThemeTokens(accent="#1d4ed8"))
    admin_brand = Brand(
        name="Backoffice",
        tokens=ThemeTokens(accent=ColorPair("#7c3aed", "#c4b5fd")),
    )
    panel = AdminPackage(
        path="/ops",
        resources=(Resource(User),),
        can_enter=anyone,
        brand=admin_brand,
    )
    opts = replace(app_options(panel), brand=app_brand)

    async with Browser(opts) as client:
        login = await client.get("/ops/login")
        login.assert_ok()
        login.assert_see("Backoffice")
        login.assert_see("/ops/_theme.css?v=")
        login.assert_dont_see(client.app.theme_stylesheet.url)

        # The panel override stylesheet is accessible before sign-in with immutable caching.
        marker = 'href="/ops/_theme.css?v='
        start = login.text.index(marker) + len('href="')
        css_url = login.text[start : login.text.index('"', start)]
        css = await client.get(css_url)
        css.assert_ok()
        assert css.headers["content-type"] == "text/css; charset=utf-8"
        assert css.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "--karu-accent: light-dark(#7c3aed, #c4b5fd);" in css.text


async def test_workflow_history_table_and_svg_fragment_favicon() -> None:
    app_brand = Brand(name="Northstar", favicon="/static/icons.svg#mark")
    panel = AdminPackage(resources=(Resource(User),), can_enter=anyone)
    opts = replace(app_options(panel), brand=app_brand)

    async with Browser(opts) as client:
        login = await client.get("/admin/login")
        login.assert_ok()
        login.assert_see('href="/static/icons.svg#mark" type="image/svg+xml"')

        async with client.app.scope():
            rendered = client.app.views.render(
                "admin::workflows/show",
                {
                    "menu": [],
                    "can_operate": True,
                    "has_workflows": True,
                    "has_features": False,
                    "run": type("Run", (), {"id": "wf-1", "name": "demo", "parent_run_id": None})(),
                    "row": type("Row", (), {"status": "done", "waits_for": "", "error": ""})(),
                    "parent_url": None,
                    "created_at": "2026-01-01",
                    "completed_at": "2026-01-01",
                    "payload": "{}",
                    "result": "",
                    "retry_url": None,
                    "cancel_url": None,
                    "events": [type("Ev", (), {"kind": "step", "key": "send", "at": "12:00"})()],
                },
            )
        assert 'data-label="What"' in rendered
        assert 'data-label="Name"' in rendered
        assert 'data-label="When"' in rendered
