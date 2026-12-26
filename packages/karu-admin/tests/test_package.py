"""The package's shape, and what an app needs for it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from admin_app import Browser, app_options, signed_in
from karu import App, Options, Routes, StartupError
from karu.config import read_testing_env
from karu.openapi import OpenAPIConfig
from karu.routing import Router
from karu.testing import assert_translations_complete
from karu.testing.contracts import contract_package
from karu.web import Request, Response, html, json_response

import karu_admin
from karu_admin import AdminPackage, anyone

SOURCE = Path(karu_admin.__file__).parent


async def test_the_package_follows_the_standard() -> None:
    await contract_package(AdminPackage())


def test_every_text_is_translated() -> None:
    options = Options(
        env=read_testing_env(),
        base_path=SOURCE,
        locales_path=str(SOURCE / "locales"),
        views_path=str(SOURCE / "views"),
    )
    assert_translations_complete(App(options))


async def test_an_app_without_users_does_not_start() -> None:
    with pytest.raises(StartupError, match="AdminPackage needs to know the app's users"):
        async with Browser(replace(app_options(), users=None)):
            pass


async def test_every_page_but_the_sign_in_asks_who_is_there() -> None:
    """A new page can't be left open by mistake."""
    async with Browser(app_options()) as client:
        pages = [entry for entry in client.app.route_entries() if entry.name.startswith("admin.")]
        assert len(pages) >= 4
        public = (
            "admin.login",
            "admin.login.store",
            "admin.logout",
            "admin.setup",
            "admin.setup.store",
        )
        for page in pages:
            if page.name in public:
                continue
            names = page.middleware_names
            assert names.index("Authenticate") < names.index("RequireAccess"), page.name


async def test_the_panel_can_have_another_address() -> None:
    from karu_admin import anyone

    async with Browser(app_options(AdminPackage(path="/back/office/"))) as client:
        (await client.get("/back/office")).assert_redirect("/back/office/login")
        (await client.get("/back/office/login")).assert_redirect("/back/office/setup")
        (await client.get("/admin")).assert_not_found()

    async with Browser(app_options(AdminPackage(path="/back/office/", can_enter=anyone))) as client:
        (await client.get("/back/office")).assert_redirect("/back/office/login")
        (await client.get("/back/office/login")).assert_see('action="/back/office/login"')
        (await client.get("/admin")).assert_not_found()


async def test_admin_routes_are_excluded_from_openapi() -> None:
    from karu.brand import Brand

    async def ping(_request: Request) -> Response:
        return json_response({"ok": True})

    def api_routes(router: Router) -> None:
        router.get("/ping", ping).name("api.ping")

    options = replace(
        app_options(AdminPackage(brand=Brand(name="Acme"))),
        routes=Routes(api=api_routes),
        openapi=OpenAPIConfig(title="Demo"),
    )
    async with Browser(options) as client:
        spec = (
            await client.get("/openapi.json", headers={"accept": "application/json"})
        ).assert_ok()
        paths = spec.json()["paths"]
        assert "/api/ping" in paths
        assert [p for p in paths if p == "/admin" or p.startswith("/admin/")] == []


async def test_root_mounted_panel_does_not_hijack_host_routes_or_wildcards() -> None:
    from karu.web import text

    async def ping(_request: Request) -> Response:
        return json_response({"ok": True})

    async def page(request: Request) -> Response:
        return text(f"page:{request.path_value('slug')}")

    def api_routes(router: Router) -> None:
        router.get("/ping", ping).name("api.ping")

    def web_routes(router: Router) -> None:
        router.get("/{slug:path}", page).name("pages.show")

    options = replace(app_options(AdminPackage(path="/")), routes=Routes(api=api_routes))
    async with Browser(options) as client:
        (await client.get("/")).assert_redirect("/login")
        (await client.get("/api/ping", headers={"accept": "application/json"})).assert_ok()
        (
            await client.get("/api/missing", headers={"accept": "application/json"})
        ).assert_not_found()
        (await client.post("/api/ping", headers={"accept": "application/json"})).assert_status(405)
        opts = await client.options("/api/ping", headers={"accept": "application/json"})
        opts.assert_ok()
        assert "GET" in opts.headers["allow"]
        assert "OPTIONS" in opts.headers["allow"]

    with_wildcard = replace(
        app_options(AdminPackage(path="/")),
        routes=Routes(api=api_routes, web=web_routes),
    )
    async with Browser(with_wildcard) as client:
        (await client.get("/")).assert_redirect("/login")
        (await client.get("/docs/guide")).assert_ok().assert_see("page:docs/guide")


async def test_the_menu_leads_to_the_page_builder_and_the_content_studio() -> None:
    async def nothing(_request: Request) -> Response:
        return html("")

    def web(router: Router) -> None:
        router.get("/builder", nothing).name("pages.index")
        router.get("/builder/blocks", nothing).name("pages.synced_blocks.index")
        router.get("/studio", nothing).name("content.index")
        router.get("/studio/session", nothing).name("content.session.show")

    options = replace(app_options(AdminPackage(can_enter=anyone)), routes=Routes(web=web))
    async with signed_in(options) as client:
        page = (await client.get("/admin")).assert_ok()
        page.assert_see('<a href="/builder">Page builder</a>')
        page.assert_see('<a href="/studio">Content studio</a>')
