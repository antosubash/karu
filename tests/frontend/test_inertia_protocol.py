"""Phase 4 Slice 4-2 tests: karu.inertia v3 protocol, app wiring, SSR, DevTools, assert_inertia."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

import karu.inertia as inertia_mod
from karu._internal.errors import HttpError, ValidationError
from karu.app import App
from karu.config.env import Env, read_testing_env
from karu.config.models import InertiaConfig, from_env
from karu.console.builtin import default_commands, standalone_commands
from karu.crypt.encrypter import generate_key
from karu.head import Head, HeadConfig
from karu.inertia import (
    DevToolsRecorder,
    InertiaMiddleware,
    Page,
    SSRClient,
    always,
    deep_merge,
    defer,
    lazy,
    merge,
    once,
    optional,
    preserve_big_integers,
    scroll,
    validate_inertia_location,
)
from karu.options import Options, Routes
from karu.pagination.cursor import CursorPaginator
from karu.session.middleware import StartSession
from karu.session.stores import MemorySessionStore
from karu.testing import TestClient
from karu.web.request import Request
from karu.web.response import Response, redirect


def _write_root_view(views_dir: Path, name: str = "app.html", body: str | None = None) -> None:
    views_dir.mkdir(parents=True, exist_ok=True)
    content = body or (
        "<!doctype html><html><head>{{ inertia_head }}</head><body>{{ inertia_body }}</body></html>"
    )
    (views_dir / name).write_text(content, encoding="utf-8")


def _make_app(
    tmp_path: Path,
    routes_web: Any,
    *,
    env_overrides: dict[str, str] | None = None,
    middleware_hook: Any = None,
    packages: tuple[Any, ...] = (),
    inertia_version: Any = "v1",
    inertia_ssr: Any = None,
    head_config: HeadConfig | None = None,
    root_view_body: str | None = None,
    register_hook: Any = None,
) -> App:
    views_dir = tmp_path / "resources" / "views"
    public_dir = tmp_path / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    _write_root_view(views_dir, body=root_view_body)
    overrides = {"APP_KEY": generate_key(), "APP_ENV": "testing", "SESSION_SECURE_COOKIE": "false"}
    if env_overrides:
        overrides.update(env_overrides)
    env = read_testing_env(overrides, root=tmp_path)
    return App(
        Options(
            env=env,
            packages=packages,
            routes=Routes(web=routes_web),
            middleware=middleware_hook,
            register=register_hook,
            head=head_config,
            inertia_version=inertia_version,
            inertia_ssr=inertia_ssr,
            session_store=MemorySessionStore(),
        )
    )


def test_live_export_and_config_from_env() -> None:
    assert hasattr(inertia_mod, "live")
    assert hasattr(inertia_mod, "broadcast_live")
    assert hasattr(inertia_mod, "LiveProp")
    env = Env(
        {
            "VIEWS_PATH": "templates",
            "PUBLIC_PATH": "static",
            "INERTIA_ROOT_VIEW": "root",
            "INERTIA_SSR_ENABLED": "true",
            "INERTIA_SSR_URL": "http://127.0.0.1:9999/render",
            "INERTIA_SSR_TIMEOUT": "3500ms",
            "INERTIA_DEVTOOLS_HOSTS": "localhost, *.local.test",
            "INERTIA_ENCRYPT_HISTORY": "true",
        }
    )
    cfg = from_env(env)
    assert not env.errors
    assert cfg.views.path == "templates"
    assert cfg.views.public_path == "static"
    assert cfg.inertia == InertiaConfig(
        root_view="root",
        ssr_enabled=True,
        ssr_url="http://127.0.0.1:9999/render",
        ssr_timeout=3.5,
        devtools_hosts=("localhost", "*.local.test"),
        encrypt_history=True,
    )


async def test_initial_html_xss_escaping_and_xhr_visit(tmp_path: Path) -> None:
    evil = "</script><script>alert(1)</script> & \u2028\u2029 &amp;"

    async def home(request: Request) -> Response:
        return await request.app.inertia.render(
            request,
            "Home",
            {"evil": evil, "nothing": None},
            head=Head(request.app.head_config).title("Welcome"),
        )

    app = _make_app(
        tmp_path,
        lambda router: router.get("/", home),
        head_config=HeadConfig(site_name="Karu"),
    )
    async with TestClient(app) as client:
        html_resp = await client.get("/")
        html_resp.assert_ok()
        assert "X-Inertia" in html_resp.headers.get("vary", "")
        assert "</script><script>" not in html_resp.text
        assert "\\u003c/script\\u003e" in html_resp.text
        assert "\\u0026" in html_resp.text
        assert "\\u2028" in html_resp.text
        assert "\\u2029" in html_resp.text
        assert ">Welcome — Karu</title>" in html_resp.text
        (
            html_resp.assert_inertia("Home")
            .where("evil", evil)
            .where("nothing", None)
            .has("errors")
            .where("errors", {})
        )

        xhr_resp = await client.get("/", headers={"X-Inertia": "true", "X-Inertia-Version": "v1"})
        xhr_resp.assert_ok()
        xhr_resp.assert_header("X-Inertia", "true")
        assert "X-Inertia" in xhr_resp.headers.get("vary", "")
        payload = json.loads(xhr_resp.content)
        assert "nothing" in payload["props"]
        assert payload["props"]["nothing"] is None
        xhr_resp.assert_inertia("Home").where("evil", evil).where("nothing", None)


async def test_callable_and_bare_template_helpers(tmp_path: Path) -> None:
    body = (
        "<!doctype html><html><head>{{ inertia_head() }}{{ vite_react_refresh() }}</head>"
        "<body>{{ inertia_body() }}</body></html>"
    )

    async def page(request: Request) -> Response:
        return await request.app.inertia.render(request, "Test", {"ok": True})

    app = _make_app(tmp_path, lambda router: router.get("/", page), root_view_body=body)
    async with TestClient(app) as client:
        res = await client.get("/")
        res.assert_ok().assert_inertia("Test").where("ok", True)


async def test_version_mismatch_409_reflash_and_303_conversion(tmp_path: Path) -> None:
    version = {"val": "v1"}

    async def seed_flash(request: Request) -> Response:
        request.app.inertia.flash("notice", "saved", request=request)
        return redirect("/after")

    async def after(request: Request) -> Response:
        return await request.app.inertia.render(request, "After", {"ok": True})

    async def update(request: Request) -> Response:
        return redirect("/after", status=302)

    async def destroy(request: Request) -> Response:
        return redirect("/after", status=302)

    async def patch_item(request: Request) -> Response:
        return redirect("/after", status=302)

    def routes(router: Any) -> None:
        router.post("/seed", seed_flash)
        router.get("/after", after)
        router.put("/item", update)
        router.patch("/item", patch_item)
        router.delete("/item", destroy)

    def mw(stacks: Any) -> None:
        stacks.web.append(StartSession(MemorySessionStore()))
        stacks.web.append(InertiaMiddleware())

    app = _make_app(
        tmp_path,
        routes,
        middleware_hook=mw,
        inertia_version=lambda: version["val"],
    )
    async with TestClient(app) as client:
        # Flash then hit stale version on X-Inertia GET -> 409 + X-Inertia-Location + flash kept
        r_seed = await client.post("/seed", follow_redirects=False)
        r_seed.assert_redirect("/after")

        version["val"] = "v2"
        r_stale = await client.get(
            "/after",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
        )
        r_stale.assert_status(409)
        assert r_stale.headers["x-inertia-location"].endswith("/after")
        assert "X-Inertia" in r_stale.headers.get("vary", "")

        # Subsequent full visit still receives the reflashed Inertia flash data
        r_reload = await client.get("/after")
        r_reload.assert_ok().assert_inertia("After").flash("notice", "saved")

        # PUT / PATCH / DELETE 302 -> 303 on Inertia requests
        for method in ("PUT", "PATCH", "DELETE"):
            r_mut = await client.request(
                method,
                "/item",
                headers={"X-Inertia": "true"},
                follow_redirects=False,
            )
            r_mut.assert_status(303)

        # Non-Inertia PUT keeps 302
        r_plain = await client.request("PUT", "/item", follow_redirects=False)
        r_plain.assert_status(302)


def test_location_validation_blocks_unsafe_urls() -> None:
    assert validate_inertia_location("/dashboard") == "/dashboard"
    assert validate_inertia_location("https://example.com/auth") == "https://example.com/auth"
    for bad in (
        "",
        "javascript:alert(1)",
        "data:text/html,<h1>hi</h1>",
        "//evil.example/path",
        "/ok\r\nSet-Cookie: a=b",
        "https://user:pass@example.com/",
        "relative/no-slash",
    ):
        with pytest.raises(ValueError):
            validate_inertia_location(bad)


async def test_location_xhr_vs_browser(tmp_path: Path) -> None:
    async def go(request: Request) -> Response:
        return request.app.inertia.location("https://example.com/sso", request=request)

    app = _make_app(tmp_path, lambda router: router.get("/go", go))
    async with TestClient(app) as client:
        xhr = await client.get("/go", headers={"X-Inertia": "true"})
        xhr.assert_status(409).assert_header("X-Inertia-Location", "https://example.com/sso")
        browser = await client.get("/go", follow_redirects=False)
        browser.assert_status(303).assert_header("Location", "https://example.com/sso")


async def test_all_prop_types_partial_reload_errors_and_big_ints(tmp_path: Path) -> None:
    calls: dict[str, int] = {"lazy": 0, "opt": 0, "defer": 0, "once": 0}
    paginator: CursorPaginator[dict[str, Any]] = CursorPaginator(
        items=[{"id": 1}, {"id": 2}],
        per_page=2,
        next_cursor="next_tok",
        prev_cursor="prev_tok",
        has_more=True,
    )

    def _bump(name: str, val: Any) -> Any:
        calls[name] += 1
        return val

    async def async_prop() -> str:
        return "async-ok"

    future_dt = datetime.now(UTC) + timedelta(minutes=10)

    async def board(request: Request) -> Response:
        sess = request.session
        if request.query_params.get("set_err") == "1":
            sess.flash_errors({"email": ["invalid"]}, bag="login")
        return await request.app.inertia.render_page(
            request,
            Page(
                component="Board",
                props={
                    "title": "Board",
                    "async_val": async_prop,
                    "always_val": always(lambda: "present"),
                    "lazy_val": lazy(lambda: _bump("lazy", "L")),
                    "opt_val": optional(lambda: _bump("opt", "O")),
                    "stats": defer(lambda: _bump("defer", {"count": 42}), group="metrics"),
                    "items": merge([1, 2]),
                    "nested": deep_merge({"a": 1}),
                    "feed": scroll(paginator, wrapper="data", page_name="cursor"),
                    "config_once": once(
                        lambda: _bump("once", {"v": 1}),
                        key="app_cfg",
                        expires=future_dt,
                    ),
                    "big": 9_007_199_254_740_993,
                    "small": 42,
                    "flag": True,
                },
                encrypt_history=True,
                clear_history=True,
                preserve_fragment=True,
                preserve_big_integers=True,
                flash={"toast": "hello"},
            ),
        )

    store = MemorySessionStore()

    def mw(stacks: Any) -> None:
        stacks.web.append(StartSession(store))
        stacks.web.append(InertiaMiddleware())

    app = _make_app(tmp_path, lambda router: router.get("/board", board), middleware_hook=mw)
    async with TestClient(app) as client:
        # Initial visit
        r1 = await client.get("/board?set_err=1")
        r1.assert_ok()
        page1 = (
            r1.assert_inertia("Board")
            .where("title", "Board")
            .where("async_val", "async-ok")
            .where("always_val", "present")
            .missing("lazy_val")
            .missing("opt_val")
            .missing("stats")
            .has_deferred("stats", group="metrics")
            .has_merged("items")
            .has_merged("nested")
            .where("feed.data", [{"id": 1}, {"id": 2}])
            .where("big", "9007199254740993")
            .where("small", 42)
            .where("flag", True)
            .flash("toast", "hello")
            .encrypted_history(True)
            .count("items", 2)
            .page
        )
        assert page1["clearHistory"] is True
        assert page1["preserveFragment"] is True
        assert page1["scrollProps"]["feed"] == {
            "pageName": "cursor",
            "previousPage": "prev_tok",
            "nextPage": "next_tok",
            "currentPage": None,
            "reset": False,
        }
        assert page1["onceProps"]["app_cfg"]["prop"] == "config_once"
        assert isinstance(page1["onceProps"]["app_cfg"]["expiresAt"], int)
        assert calls == {"lazy": 0, "opt": 0, "defer": 0, "once": 1}

        # Partial reload requesting lazy_val, stats, items (reset items), excluding once prop
        r2 = await client.get(
            "/board",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Partial-Component": "Board",
                "X-Inertia-Partial-Data": "lazy_val,stats,items,feed",
                "X-Inertia-Partial-Except": "title",
                "X-Inertia-Reset": "items,feed",
                "X-Inertia-Except-Once-Props": "app_cfg",
            },
        )
        page2 = (
            r2.assert_inertia("Board")
            .where("lazy_val", "L")
            .where("stats", {"count": 42})
            .where("always_val", "present")
            .missing("title")
            .missing("opt_val")
            .missing("config_once")
            .page
        )
        assert "mergeProps" not in page2  # items was reset
        assert page2["scrollProps"]["feed"]["reset"] is True
        assert calls == {"lazy": 1, "opt": 0, "defer": 1, "once": 1}

        # Session error bag resolution via X-Inertia-Error-Bag
        r3 = await client.get("/board?set_err=1")
        r3.assert_ok()
        r_bag = await client.get(
            "/board?set_err=1",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Error-Bag": "login",
            },
        )
        r_bag.assert_inertia("Board").where("errors.login.email", ["invalid"])

    # Direct helper check on preserve_big_integers
    assert preserve_big_integers(
        {"a": True, "b": 10**20, "c": (-10) ** 20 + 1, "d": [5, 10**18]}
    ) == {
        "a": True,
        "b": str(10**20),
        "c": str((-10) ** 20 + 1),
        "d": [5, str(10**18)],
    }


async def test_ssr_title_deduplication_fallback_and_without_ssr(tmp_path: Path) -> None:
    seen_calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal seen_calls
        seen_calls += 1
        data = json.loads(request.content)
        if data["component"] == "Fail":
            return httpx2.Response(500, text="boom")
        if data["component"] == "FullRoot":
            return httpx2.Response(
                200,
                json={
                    "head": ["<title>Full SSR</title>"],
                    "body": (
                        '<script data-page="app" type="application/json">'
                        '{"component":"FullRoot","props":{},"url":"/full-root","version":"v1"}'
                        '</script><div data-server-rendered="true" id="app"><main>Full</main></div>'
                    ),
                },
            )
        return httpx2.Response(
            200,
            json={
                "head": ["<TITLE>SSR Title</TITLE>", '<meta name="x-ssr" content="1">'],
                "body": "<main>SSR</main>",
            },
        )

    ssr = SSRClient("http://ssr.local/render", transport=httpx2.MockTransport(handler))

    def routes(router: Any) -> None:
        router.inertia("/ok", "Ok", {"a": 1})

        async def fail_page(request: Request) -> Response:
            return await request.app.inertia.render(
                request, "Fail", {"a": 2}, head=Head(request.app.head_config).title("Fallback")
            )

        async def no_ssr(request: Request) -> Response:
            return await request.app.inertia.render_page(
                request,
                Page(
                    component="NoSSR",
                    without_ssr=True,
                    head=Head(request.app.head_config).title("Client"),
                ),
            )

        async def with_head(request: Request) -> Response:
            return await request.app.inertia.render(
                request, "WithHead", {"x": 1}, head=Head(request.app.head_config).title("Server")
            )

        router.get("/head", with_head)
        router.inertia("/full-root", "FullRoot", {"x": 1})
        router.get("/fail", fail_page)
        router.get("/no-ssr", no_ssr)

    app = _make_app(tmp_path, routes, inertia_ssr=ssr)
    async with TestClient(app) as client:
        r_head = await client.get("/head")
        r_head.assert_ok()
        assert "<TITLE>SSR Title</TITLE>" in r_head.text
        assert ">Server — Karu</title>" not in r_head.text
        assert "<main>SSR</main>" in r_head.text

        r_full = await client.get("/full-root")
        r_full.assert_ok()
        assert r_full.text.count('data-page="app"') == 1
        assert r_full.text.count('id="app"') == 1
        assert '<div data-server-rendered="true" id="app"><main>Full</main></div>' in r_full.text

        r_fail = await client.get("/fail")
        r_fail.assert_ok()
        assert ">Fallback — Karu</title>" in r_fail.text
        assert '<div id="app"></div>' in r_fail.text

        before = seen_calls
        r_no_ssr = await client.get("/no-ssr")
        r_no_ssr.assert_ok()
        assert seen_calls == before
        assert ">Client — Karu</title>" in r_no_ssr.text


async def test_ssr_network_error_and_bad_json_fallback() -> None:
    def boom(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("timed out")

    c1 = SSRClient("http://ssr.local/render", transport=httpx2.MockTransport(boom))
    assert await c1.render({"component": "X", "props": {}}) is None

    c2 = SSRClient(
        "http://ssr.local/render",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, text="not-json")),
    )
    assert await c2.render({"component": "X", "props": {}}) is None


async def test_a_hung_ssr_server_is_left_alone_for_a_while(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr("karu.dates.now", lambda: now)
    calls = 0
    hung = True

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if hung:
            raise httpx2.ReadTimeout("")
        return httpx2.Response(200, json={"head": [], "body": "<main>SSR</main>"})

    client = SSRClient("http://ssr.local/render", transport=httpx2.MockTransport(handler))
    page = {"component": "X", "props": {}}
    for _ in range(5):
        assert await client.render(page) is None
    assert calls == 3  # the fourth and fifth pages did not wait

    now += timedelta(seconds=31)
    assert await client.render(page) is None  # one page tries again
    assert await client.render(page) is None
    assert calls == 4

    now += timedelta(seconds=31)
    hung = False
    assert await client.render(page) is not None
    assert await client.render(page) is not None
    assert calls == 6


async def test_an_ssr_error_for_one_page_does_not_stop_the_others() -> None:
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(500)

    client = SSRClient("http://ssr.local/render", transport=httpx2.MockTransport(handler))
    for _ in range(5):
        assert await client.render({"component": "X", "props": {}}) is None
    assert calls == 5


def test_devtools_strictly_local_and_host_checked() -> None:
    prod_rec = DevToolsRecorder(app_env="production", allowed_hosts=("*",))
    assert not prod_rec.is_enabled()
    prod_rec.record(
        host="127.0.0.1",
        method="GET",
        url="/",
        component="Home",
        status=200,
        is_xhr=False,
        props_keys=(),
    )
    assert prod_rec.entries() == ()

    local_default = DevToolsRecorder(app_env="local")
    assert local_default.is_enabled()
    local_default.record(
        host="evil.example",
        method="GET",
        url="/",
        component="Home",
        status=200,
        is_xhr=False,
        props_keys=(),
    )
    local_default.record(
        host="127.0.0.1:8000",
        method="GET",
        url="/ok",
        component="Home",
        status=200,
        is_xhr=True,
        props_keys=("a",),
    )
    assert len(local_default.entries()) == 1
    assert local_default.entries()[0].url == "/ok"

    local_custom = DevToolsRecorder(app_env="local", allowed_hosts=("*.dev.test",))
    local_custom.record(
        host="app.dev.test:8080",
        method="GET",
        url="/",
        component="Dash",
        status=200,
        is_xhr=False,
        props_keys=(),
    )
    local_custom.record(
        host="127.0.0.1",
        method="GET",
        url="/nope",
        component="Dash",
        status=200,
        is_xhr=False,
        props_keys=(),
    )
    assert [e.url for e in local_custom.entries()] == ["/"]


async def test_middleware_render_errors_skips_validation_error(tmp_path: Path) -> None:
    async def not_found(_r: Request) -> Response:
        raise HttpError("Missing item", status_code=404)

    async def invalid(_r: Request) -> Response:
        raise ValidationError({"name": ["required"]})

    def routes(router: Any) -> None:
        router.get("/nf", not_found)
        router.post("/bad", invalid)

    app = _make_app(
        tmp_path,
        routes,
        middleware_hook=lambda stacks: stacks.web.append(InertiaMiddleware(render_errors=True)),
    )
    async with TestClient(app) as client:
        r404 = await client.get("/nf", headers={"X-Inertia": "true", "X-Inertia-Version": "v1"})
        r404.assert_status(404).assert_inertia("Error").where("status", 404).where(
            "message", "Missing item"
        )
        r422 = await client.post(
            "/bad",
            headers={"Accept": "application/json", "X-Inertia": "true"},
        )
        r422.assert_status(422).assert_validation_errors(["name"])


async def test_router_helpers_vendor_assets_publish_and_app_isolation(tmp_path: Path) -> None:
    pkg_views = tmp_path / "pkg_views"
    pkg_views.mkdir()
    (pkg_views / "banner.html").write_text("<p>PKG:{{ msg }}</p>", encoding="utf-8")

    pkg_assets = tmp_path / "pkg_assets"
    pkg_assets.mkdir()
    (pkg_assets / "logo.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8"
    )

    views_dir = tmp_path / "resources" / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    (views_dir / "plain.html").write_text("<h1>{{ title }}</h1>", encoding="utf-8")

    class DemoPkg:
        def register(self, reg: Any) -> None:
            reg.views("demo", pkg_views)
            reg.vendor_assets("demo", pkg_assets)

    def routes(router: Any) -> None:
        router.view("/plain", "plain", {"title": "Hello"})
        router.inertia("/dash", "Dashboard", {"tab": "home"})
        router.prefix("/admin").view("/banner", "demo::banner", {"msg": "hi"})
        router.prefix("/admin").inertia("/panel", "Admin/Panel", {"role": "owner"})

    app_a = _make_app(tmp_path, routes, packages=(DemoPkg(),))
    app_b = _make_app(tmp_path, lambda router: router.inertia("/dash", "Dashboard", {"tab": "b"}))
    app_a.inertia.share("shared_from", "A")
    app_b.inertia.share("shared_from", "B")

    assert any(c.name == "vendor:publish" for c in default_commands())
    assert all(c.name != "vendor:publish" for c in standalone_commands())

    async with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        (await client_a.get("/plain")).assert_ok().assert_see("<h1>Hello</h1>")
        (await client_a.get("/admin/banner")).assert_ok().assert_see("<p>PKG:hi</p>")
        (
            (await client_a.get("/dash"))
            .assert_ok()
            .assert_inertia("Dashboard")
            .where("tab", "home")
            .where("shared_from", "A")
        )
        (
            (await client_a.get("/admin/panel"))
            .assert_ok()
            .assert_inertia("Admin/Panel")
            .where("role", "owner")
        )
        (
            (await client_b.get("/dash"))
            .assert_ok()
            .assert_inertia("Dashboard")
            .where("tab", "b")
            .where("shared_from", "B")
        )

        # Vendor SVG serving with CSP sandbox + nosniff
        svg = await client_a.get("/vendor/demo/logo.svg")
        svg.assert_ok()
        assert "sandbox" in svg.headers.get("content-security-policy", "")
        assert svg.headers.get("x-content-type-options") == "nosniff"

        # VendorPublishCommand runs through CLI
        pub = await client_a.command().run("vendor:publish")
        assert pub.exit_code == 0
        assert (tmp_path / "public" / "vendor" / "demo" / "logo.svg").is_file()
        assert (tmp_path / "resources" / "views" / "vendor" / "demo" / "banner.html").is_file()
