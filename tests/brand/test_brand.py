"""Tests for karu.brand: identity, CSS token validation, theme stylesheet, and Head/View wiring."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from karu import App, Brand, Options, Routes, StartupError
from karu.brand import (
    THEME_COOKIE_NAME,
    THEME_CSS_PATH,
    ColorPair,
    ThemePreference,
    ThemeTokens,
    current_brand,
    render_theme_css,
    set_theme_mode,
    theme_cookie,
    theme_mode,
)
from karu.config import Env
from karu.head import Head, HeadConfig, Icon, ThemeColor
from karu.middleware import MiddlewareStacks
from karu.routing import Router
from karu.session import EncryptCookies
from karu.testing import TestClient
from karu.view import view
from karu.web import Request, Response, html, json_response


def test_brand_defaults_and_css_output() -> None:
    brand = Brand()
    assert brand.name == ""
    assert brand.tokens.color_scheme == "light dark"
    css = render_theme_css(brand.tokens).decode("utf-8")
    assert "--karu-color-scheme: light dark;" in css
    assert "color-scheme: light dark;" in css
    assert "--karu-bg: light-dark(" in css
    assert "--karu-accent: light-dark(" in css
    assert ':root[data-theme="light"] { --karu-color-scheme: light; color-scheme: light; }' in css
    assert ':root[data-theme="dark"] { --karu-color-scheme: dark; color-scheme: dark; }' in css


@pytest.mark.parametrize(
    "bad_color",
    [
        "",
        "   ",
        "#fff; background: url(https://evil.example/x)",
        "red} body{display:none",
        "url(https://evil.example/x.png)",
        "expression(alert(1))",
        "rgb(255, 0, 0\n)",
        "oklch(0.6 0.2 250",
        "oklch(0.6 0.2 250))",
        "#fff /* comment */",
        "<style>",
    ],
)
def test_theme_tokens_rejects_css_injection(bad_color: str) -> None:
    with pytest.raises(ValueError):
        ThemeTokens(accent=bad_color)
    with pytest.raises(ValueError):
        ColorPair(bad_color, "#000000")


@pytest.mark.parametrize(
    "bad_radius",
    ["", "1rem; color: red", "calc(1rem)", "-4px", "10px /* x */", "url(x)"],
)
def test_theme_tokens_rejects_invalid_radius(bad_radius: str) -> None:
    with pytest.raises(ValueError):
        ThemeTokens(radius=bad_radius)


@pytest.mark.parametrize(
    "bad_font",
    [
        "",
        "Inter; } body { color: red",
        'Inter", sans-serif',
        "'a\"b'\"c",
        "url(https://evil.example/font.woff2)",
        "@import 'x'",
    ],
)
def test_theme_tokens_rejects_invalid_font_stack(bad_font: str) -> None:
    with pytest.raises(ValueError):
        ThemeTokens(font_sans=bad_font)


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "data:image/svg+xml,<svg/>",
        "//evil.example/logo.svg",
        "/logo.png\r\nX-Injected: 1",
    ],
)
def test_brand_rejects_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        Brand(logo=bad_url)
    with pytest.raises(ValueError):
        Brand(favicon=bad_url)


def test_options_brand_callable_fails_fast_at_startup() -> None:
    from typing import Any, cast

    env = Env({"APP_ENV": "testing", "APP_NAME": "Acme"})
    with pytest.raises(StartupError):
        App(Options(env=env, brand=lambda cfg: Brand(tokens=ThemeTokens(accent="bad; color: red"))))

    bad_brand: Any = cast(Any, lambda cfg: "not-a-brand")
    with pytest.raises(StartupError):
        App(Options(env=env, brand=bad_brand))


async def test_theme_stylesheet_route_and_cache_headers() -> None:
    env = Env({"APP_ENV": "testing", "APP_NAME": "Acme"})
    brand = Brand(
        name="Acme Studio",
        tokens=ThemeTokens(
            accent=ColorPair("#0f766e", "#2dd4bf"),
            radius="0.75rem",
        ),
    )
    app = App(Options(env=env, brand=brand))
    assert app.brand.name == "Acme Studio"
    url = app.theme_stylesheet.url
    assert url.startswith(f"{THEME_CSS_PATH}?v=")

    async with TestClient(app) as client:
        hashed = await client.get(url)
        hashed.assert_ok()
        assert hashed.headers["content-type"] == "text/css; charset=utf-8"
        assert hashed.headers["x-content-type-options"] == "nosniff"
        assert hashed.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "--karu-accent: light-dark(#0f766e, #2dd4bf);" in hashed.text
        assert "--karu-radius: 0.75rem;" in hashed.text

        unhashed = await client.get(THEME_CSS_PATH)
        unhashed.assert_ok()
        assert unhashed.headers["cache-control"] == "no-cache"


async def test_brand_wires_into_head_and_views(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text(
        '<html data-theme="{{ theme_mode() }}"><head>'
        '<link rel="stylesheet" href="{{ theme_stylesheet() }}">'
        "{{ head.render() }}</head>"
        "<body>{{ brand.name }}|{{ brand.tagline }}</body></html>",
        encoding="utf-8",
    )

    async def index(request: Request) -> Response:
        del request
        return view("page", {"head": Head(current_brand_head_cfg(app)).title("Home")})

    def current_brand_head_cfg(target: App) -> HeadConfig:
        return target.head_config

    async def raw_brand(request: Request) -> Response:
        del request
        return json_response(current_brand().public_dict())

    def routes(r: Router) -> None:
        r.get("/", index)
        r.get("/raw", raw_brand)

    env = Env({"APP_ENV": "testing"})
    app = App(
        Options(
            env=env,
            configure=lambda cfg, _: dataclasses.replace(
                cfg, app=dataclasses.replace(cfg.app, name="FallbackApp")
            ),
            views_path=str(tmp_path),
            routes=Routes(web=routes),
            brand=Brand(
                tagline="Fast Python apps",
                favicon="/static/favicon.svg",
                apple_touch_icon="/static/touch.png",
                tokens=ThemeTokens(bg=ColorPair("#fafafa", "#111111")),
            ),
        )
    )

    async with TestClient(app) as client:
        resp = await client.get("/", headers={"Accept": "text/html"})
        resp.assert_ok()
        assert app.theme_stylesheet.url in resp.text
        assert "<title>Home — FallbackApp</title>" in resp.text
        assert 'href="/static/favicon.svg"' in resp.text
        assert 'type="image/svg+xml"' in resp.text
        assert 'rel="apple-touch-icon" href="/static/touch.png"' in resp.text
        assert 'name="theme-color" content="#fafafa" media="(prefers-color-scheme: light)"' in (
            resp.text
        )
        assert 'name="theme-color" content="#111111" media="(prefers-color-scheme: dark)"' in (
            resp.text
        )
        assert "FallbackApp|Fast Python apps" in resp.text

        raw = await client.get("/raw")
        raw.assert_ok()
        assert raw.json() == {
            "name": "FallbackApp",
            "tagline": "Fast Python apps",
            "logo": None,
            "logo_dark": None,
            "favicon": "/static/favicon.svg",
        }


def test_head_page_overrides_brand_defaults() -> None:
    env = Env({"APP_ENV": "testing", "APP_NAME": "Acme"})
    app = App(
        Options(
            env=env,
            brand=Brand(
                favicon="/brand.svg",
                tokens=ThemeTokens(bg=ColorPair("#ffffff", "#000000")),
            ),
        )
    )
    rendered = str(
        Head(app.head_config)
        .icon(Icon(href="/custom.ico"))
        .theme_color(ThemeColor("#123456"))
        .render()
    )
    assert "/custom.ico" in rendered
    assert "/brand.svg" not in rendered
    assert "#123456" in rendered
    assert "#ffffff" not in rendered


async def test_theme_preference_middleware_and_cookie() -> None:
    from karu.crypt import generate_key

    def configure_mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(except_=(THEME_COOKIE_NAME,)), ThemePreference())

    async def page(request: Request) -> Response:
        del request
        return html(f'<html data-theme="{theme_mode()}">')

    async def set_mode(request: Request) -> Response:
        mode = request.path_value("mode")
        set_theme_mode(mode)
        return html(f"set:{theme_mode()}").with_cookie(theme_cookie(mode, secure=False))

    def routes(r: Router) -> None:
        r.get("/", page)
        r.post("/theme/{mode}", set_mode)

    env = Env({"APP_ENV": "testing", "APP_KEY": generate_key()})
    app = App(Options(env=env, routes=Routes(web=routes), middleware=configure_mw))

    async with TestClient(app) as client:
        initial = await client.get("/")
        initial.assert_ok()
        assert initial.text == '<html data-theme="">'

        switched = await client.post("/theme/dark")
        switched.assert_ok()
        assert switched.text == "set:dark"

        reloaded = await client.get("/")
        reloaded.assert_ok()
        assert reloaded.text == '<html data-theme="dark">'
        assert "Cookie" in reloaded.headers.get("vary", "")

        # Tampered/unknown cookie values fall back to system ("")
        bad = await client.get("/", cookies={THEME_COOKIE_NAME: "neon;injected"})
        bad.assert_ok()
        assert bad.text == '<html data-theme="">'

        reset = await client.post("/theme/system")
        reset.assert_ok()
        assert reset.text == "set:"
        after_reset = await client.get("/")
        assert after_reset.text == '<html data-theme="">'


async def test_fallback_error_page_uses_app_brand_and_theme_stylesheet() -> None:
    env = Env({"APP_ENV": "production", "APP_DEBUG": "false", "APP_NAME": "Acme"})
    app = App(
        Options(
            env=env,
            brand=Brand(name="Northstar"),
        )
    )
    async with TestClient(app) as client:
        missing = await client.get("/does-not-exist", headers={"Accept": "text/html"})
        missing.assert_status(404)
        assert "viewport-fit=cover" in missing.text
        assert app.theme_stylesheet.url in missing.text
        assert "404 — Page not found. · Northstar" in missing.text


async def test_theme_stylesheet_survives_wildcard_routes_and_allows_exact_override() -> None:
    from karu.web import text

    async def catch_all(request: Request) -> Response:
        return text(f"page:{request.path_value('slug')}")

    async def custom_theme(request: Request) -> Response:
        del request
        return Response(body=b"/* custom */", media_type="text/css; charset=utf-8")

    def wildcard_routes(r: Router) -> None:
        r.get("/{slug:path}", catch_all)

    def post_only_wildcard(r: Router) -> None:
        r.post("/{slug:path}", catch_all)

    def override_routes(r: Router) -> None:
        r.get(THEME_CSS_PATH, custom_theme)

    env = Env({"APP_ENV": "testing"})
    async with TestClient(App(Options(env=env, routes=Routes(web=wildcard_routes)))) as client:
        css = await client.get(client.app.theme_stylesheet.url)
        css.assert_ok()
        assert css.headers["content-type"] == "text/css; charset=utf-8"
        assert "--karu-bg:" in css.text
        page = await client.get("/about")
        page.assert_ok()
        assert page.text == "page:about"

    async with TestClient(App(Options(env=env, routes=Routes(web=post_only_wildcard)))) as client:
        css = await client.get(THEME_CSS_PATH)
        css.assert_ok()
        assert "--karu-bg:" in css.text

    async with TestClient(App(Options(env=env, routes=Routes(web=override_routes)))) as client:
        css = await client.get(THEME_CSS_PATH)
        css.assert_ok()
        assert css.text == "/* custom */"


def test_brand_favicon_type_handles_fragments_and_rejects_non_str_name() -> None:
    from typing import Any, cast

    svg_frag = Brand(favicon="/static/icons.svg#mark")
    assert svg_frag.favicon_type == "image/svg+xml"
    assert svg_frag.icons()[0].type == "image/svg+xml"
    assert Brand(favicon="/static/icon.png").favicon_type is None

    for bad in (None, 0, False, []):
        with pytest.raises(TypeError):
            Brand(name=cast(Any, bad))
        with pytest.raises(TypeError):
            Brand(tagline=cast(Any, bad))
        with pytest.raises(TypeError):
            Brand().with_default_name(cast(Any, bad))


async def test_starter_app_html_does_not_duplicate_brand_icons_with_inertia_head() -> None:
    from karu.inertia import InertiaMiddleware, render

    starter_views = Path(__file__).resolve().parents[2] / "starter" / "resources" / "views"

    async def home(request: Request) -> Response:
        return await render("Welcome", {"app_name": "Northstar"}, request=request)

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(InertiaMiddleware())

    def routes(r: Router) -> None:
        r.get("/", home)

    env = Env({"APP_ENV": "testing", "APP_NAME": "Northstar"})
    app = App(
        Options(
            env=env,
            views_path=str(starter_views),
            routes=Routes(web=routes),
            middleware=mw,
            brand=Brand(
                name="Northstar",
                favicon="/static/northstar.svg#mark",
                apple_touch_icon="/static/touch.png",
            ),
        )
    )
    async with TestClient(app) as client:
        resp = await client.get("/", headers={"Accept": "text/html"})
        resp.assert_ok()
        assert resp.text.count('href="/static/northstar.svg#mark"') == 1
        assert resp.text.count('href="/static/touch.png"') == 1
        assert 'type="image/svg+xml"' in resp.text
        assert "data:image/svg+xml" not in resp.text
