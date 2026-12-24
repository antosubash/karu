"""Regression tests for Phase 4 Codex review findings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import httpx2
import pytest

import karu.inertia as inertia_mod
from karu._internal.clock import FrozenClock
from karu._internal.scope import UnitScope, enter_unit
from karu.app import App
from karu.config.env import read_testing_env
from karu.crypt.encrypter import generate_key
from karu.inertia import InertiaMiddleware, SSRClient, once, scroll
from karu.inertia.props import resolve_expires_ms
from karu.options import Options, Routes
from karu.pagination.cursor import CursorPaginator
from karu.session.middleware import StartSession
from karu.session.stores import MemorySessionStore
from karu.testing import TestClient
from karu.web.request import Request
from karu.web.response import Response, redirect

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_app(
    tmp_path: Path,
    routes_web: Any,
    *,
    middleware_hook: Any = None,
    inertia_ssr: SSRClient | bool | None = None,
) -> App:
    views_dir = tmp_path / "resources" / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    (views_dir / "app.html").write_text(
        "<!doctype html><html><head>{{ inertia_head }}</head>"
        "<body>{{ inertia_body }}</body></html>",
        encoding="utf-8",
    )
    (tmp_path / "public").mkdir(parents=True, exist_ok=True)
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "APP_ENV": "testing",
            "SESSION_SECURE_COOKIE": "false",
        },
        root=tmp_path,
    )
    return App(
        Options(
            env=env,
            routes=Routes(web=routes_web),
            middleware=middleware_hook,
            inertia_version="v1",
            inertia_ssr=inertia_ssr,
            session_store=MemorySessionStore(),
        )
    )


async def test_once_prop_retains_metadata_when_skipped_via_except_header(tmp_path: Path) -> None:
    calls = 0

    def load_cfg() -> dict[str, str]:
        nonlocal calls
        calls += 1
        return {"theme": "dark"}

    async def page(request: Request) -> Response:
        return await request.app.inertia.render(
            request,
            "Settings",
            {"cfg": once(load_cfg, key="shared_cfg", expires=timedelta(minutes=5))},
        )

    app = _make_app(tmp_path, lambda router: router.get("/settings", page))
    async with TestClient(app) as client:
        first = await client.get(
            "/settings",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
        )
        first_page = first.assert_inertia("Settings").where("cfg", {"theme": "dark"}).page
        assert first_page["onceProps"]["shared_cfg"]["prop"] == "cfg"
        assert isinstance(first_page["onceProps"]["shared_cfg"]["expiresAt"], int)
        assert calls == 1

        second = await client.get(
            "/settings",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Except-Once-Props": "shared_cfg",
            },
        )
        second_page = second.assert_inertia("Settings").missing("cfg").page
        assert second_page["onceProps"]["shared_cfg"] == {"prop": "cfg"}
        assert calls == 1


async def test_scroll_prop_emits_merge_and_prepend_props_and_honors_reset(tmp_path: Path) -> None:
    paginator: CursorPaginator[dict[str, int]] = CursorPaginator(
        items=[{"id": 1}, {"id": 2}],
        per_page=2,
        next_cursor="n2",
        prev_cursor="p0",
        has_more=True,
    )

    async def feed(request: Request) -> Response:
        return await request.app.inertia.render(
            request,
            "Feed",
            {
                "items": scroll(paginator, wrapper="data"),
                "raw_items": scroll([{"id": 9}], wrapper=""),
            },
        )

    app = _make_app(tmp_path, lambda router: router.get("/feed", feed))
    async with TestClient(app) as client:
        append_resp = await client.get(
            "/feed",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
        )
        append_page = append_resp.assert_inertia("Feed").page
        assert append_page["mergeProps"] == ["items.data", "raw_items"]
        assert "prependProps" not in append_page

        prepend_resp = await client.get(
            "/feed",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Infinite-Scroll-Merge-Intent": "prepend",
            },
        )
        prepend_page = prepend_resp.assert_inertia("Feed").page
        assert prepend_page["prependProps"] == ["items.data", "raw_items"]
        assert "mergeProps" not in prepend_page

        reset_resp = await client.get(
            "/feed",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Reset": "items,raw_items",
            },
        )
        reset_page = reset_resp.assert_inertia("Feed").page
        assert "mergeProps" not in reset_page
        assert "prependProps" not in reset_page
        assert reset_page["scrollProps"]["items"]["reset"] is True


async def test_ssr_full_inertia_body_emits_single_root(tmp_path: Path) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "head": ["<title>SSR</title>"],
                "body": (
                    '<script data-page="app" type="application/json">'
                    '{"component":"Home","props":{},"url":"/","version":"v1"}'
                    '</script><div data-server-rendered="true" id="app"><h1>Hi</h1></div>'
                ),
            },
        )

    ssr = SSRClient("http://ssr.local/render", transport=httpx2.MockTransport(handler))
    app = _make_app(
        tmp_path,
        lambda router: router.inertia("/", "Home", {"ok": True}),
        inertia_ssr=ssr,
    )
    async with TestClient(app) as client:
        resp = await client.get("/")
        resp.assert_ok()
        assert resp.text.count('data-page="app"') == 1
        assert resp.text.count('id="app"') == 1
        assert "<h1>Hi</h1>" in resp.text


async def test_named_error_bag_nested_and_default_flat(tmp_path: Path) -> None:
    store = MemorySessionStore()

    async def form(request: Request) -> Response:
        if request.query_params.get("bag") == "login":
            request.session.flash_errors({"email": ["required"]}, bag="login")
        elif request.query_params.get("bag") == "default":
            request.session.flash_errors({"name": ["too short"]})
        return await request.app.inertia.render(request, "Form", {})

    def mw(stacks: Any) -> None:
        stacks.web.append(StartSession(store))
        stacks.web.append(InertiaMiddleware())

    app = _make_app(tmp_path, lambda router: router.get("/form", form), middleware_hook=mw)
    async with TestClient(app) as client:
        await client.get("/form?bag=login")
        named = await client.get(
            "/form",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Error-Bag": "login",
            },
        )
        named.assert_inertia("Form").where("errors", {"login": {"email": ["required"]}})

        empty_named = await client.get(
            "/form",
            headers={
                "X-Inertia": "true",
                "X-Inertia-Version": "v1",
                "X-Inertia-Error-Bag": "other",
            },
        )
        empty_named.assert_inertia("Form").where("errors", {})

        await client.get("/form?bag=default")
        default_bag = await client.get(
            "/form",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
        )
        default_bag.assert_inertia("Form").where("errors", {"name": ["too short"]})


def test_vite_configs_include_hot_file_plugin() -> None:
    for cfg_path in (
        REPO_ROOT / "starter" / "vite.config.ts",
        REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template" / "vite.config.ts",
    ):
        text = cfg_path.read_text(encoding="utf-8")
        assert "karu-hot-file" in text
        assert "public/hot" in text
        assert "writeFileSync" in text
        assert "unlinkSync" in text


def test_starter_template_routes_include_inertia_middleware() -> None:
    template_app = REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template" / "app"
    routes_path = template_app / "routes" / "web.py"
    text = routes_path.read_text(encoding="utf-8")
    assert "from karu.inertia import InertiaMiddleware" in text
    assert "InertiaMiddleware(" in text


async def test_location_and_middleware_redirects_vary_on_x_inertia(tmp_path: Path) -> None:
    async def go(request: Request) -> Response:
        return request.app.inertia.location("https://example.com/auth", request=request)

    async def plain_redirect(request: Request) -> Response:
        del request
        return redirect("/after", status=302)

    def routes(router: Any) -> None:
        router.get("/go", go)
        router.get("/redir", plain_redirect)

    app = _make_app(
        tmp_path,
        routes,
        middleware_hook=lambda stacks: stacks.web.append(InertiaMiddleware()),
    )
    async with TestClient(app) as client:
        xhr = await client.get("/go", headers={"X-Inertia": "true"})
        xhr.assert_status(409)
        assert "x-inertia" in xhr.headers.get("vary", "").lower()

        browser = await client.get("/go", follow_redirects=False)
        browser.assert_status(303)
        assert "x-inertia" in browser.headers.get("vary", "").lower()

        plain = await client.get("/redir", follow_redirects=False)
        plain.assert_status(302)
        assert "x-inertia" in plain.headers.get("vary", "").lower()

    # Direct module helper without app manager also sets Vary on 303.
    direct = inertia_mod.location("https://example.com/direct")
    assert direct.status == 303
    assert "x-inertia" in direct.headers.get("vary", "").lower()


async def test_once_prop_expiry_uses_karu_controllable_clock() -> None:
    frozen = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
    clock = FrozenClock(frozen)
    unit = UnitScope(app=None, clock=clock)
    async with enter_unit(unit):
        expires_ms = resolve_expires_ms(timedelta(minutes=5))
        expected = int((frozen + timedelta(minutes=5)).timestamp() * 1000)
        assert expires_ms == expected


def test_mime_registries_are_immutable_mapping_proxies() -> None:
    from karu.web._mime import STATIC_MIME_TYPES, UNSANDBOXED_STATIC_EXTS

    mimes: Any = STATIC_MIME_TYPES
    assert isinstance(mimes, MappingProxyType)
    assert isinstance(UNSANDBOXED_STATIC_EXTS, frozenset)
    with pytest.raises(TypeError):
        mimes[".evil"] = "text/plain"
