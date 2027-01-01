"""Tests for karu.pwa: manifest, icons, service worker, offline page and startup checks."""

from __future__ import annotations

import json
import re
import struct
import zlib
from typing import Any

import pytest
from karu_contrib.admin import AdminPackage
from karu_contrib.content import Collection, ContentPackage
from karu_contrib.pages import PagesPackage
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Brand, Options, Routes, StartupError, orm
from karu.auth import ModelUsers
from karu.brand import ColorPair, ThemeTokens
from karu.config import Env, read_testing_env
from karu.head import HeadConfig, Icon
from karu.pwa import (
    PWA,
    AppIcon,
    Screenshot,
    ShareTarget,
    Shortcut,
    push_subscriptions,
)
from karu.pwa.icons import ICON_SIZES, DrawnIcons
from karu.routing import Router
from karu.testing import TestClient
from karu.view import view
from karu.web import Request, Response, html


class _Base(orm.Model, DeclarativeBase):
    pass


class _Member(_Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str]
    remember_token_hash: Mapped[str | None] = mapped_column(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


def _client(pwa: PWA | None = PWA(), **options: Any) -> TestClient:  # noqa: B008
    options.setdefault("brand", Brand(name="Orders", tagline="All orders in one place"))
    return TestClient(App(Options(pwa=pwa, **options)))


async def test_the_manifest_comes_from_the_brand() -> None:
    async with _client() as client:
        res = await client.get("/manifest.webmanifest")
        res.assert_ok()
        assert res.headers["content-type"] == "application/manifest+json"
        manifest = res.json()
        assert manifest["name"] == manifest["short_name"] == "Orders"
        assert manifest["description"] == "All orders in one place"
        assert manifest["display"] == "standalone"
        assert (manifest["id"], manifest["start_url"], manifest["scope"]) == ("/", "/", "/")
        assert manifest["background_color"] == "#f6f8f8"
        assert (manifest["lang"], manifest["dir"]) == ("en", "ltr")
        assert "shortcuts" not in manifest
        found = {(icon["sizes"], icon["purpose"]) for icon in manifest["icons"]}
        assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= found
        for icon in manifest["icons"]:
            image = await client.get(icon["src"])
            image.assert_ok()
            assert image.headers["content-type"] == "image/png"
            assert "immutable" in image.headers["cache-control"]


async def test_the_manifest_takes_the_apps_own_choices() -> None:
    icon = AppIcon("/static/icon.png", "512x512", purpose="any maskable")
    pwa = PWA(
        name="Orders for everyone",
        start_url="/orders",
        orientation="portrait",
        categories=("business",),
        icons=(icon,),
        shortcuts=(Shortcut("New order", "/orders/new", description="Start one"),),
        screenshots=(Screenshot("/static/phone.png", "390x844", label="The list"),),
    )
    async with _client(pwa) as client:
        manifest = (await client.get("/manifest.webmanifest")).json()
    assert manifest["short_name"] == "Orders"  # the whole name doesn't fit below an icon
    assert manifest["id"] == "/"
    assert manifest["icons"] == [
        {
            "src": "/static/icon.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any maskable",
        }
    ]
    assert manifest["shortcuts"] == [
        {"name": "New order", "url": "/orders/new", "description": "Start one"}
    ]
    assert manifest["screenshots"][0]["form_factor"] == "narrow"


async def test_text_and_links_are_shared_by_get(tmp_path: Any) -> None:
    pwa = PWA(share_target=ShareTarget("/share"))
    async with _client(pwa, **_page(tmp_path)) as client:
        assert (await client.get("/manifest.webmanifest")).json()["share_target"] == {
            "action": "/share",
            "method": "GET",
            "params": {"title": "title", "text": "text", "url": "url"},
        }
        assert '"share":' not in (await client.get("/sw.js")).text
        assert "pwa-share.js" not in (await client.get("/")).text


async def test_files_are_shared_with_the_worker_and_never_with_the_server(tmp_path: Any) -> None:
    pwa = PWA(share_target=ShareTarget("/", files=("image/*", ".pdf")))
    async with _client(pwa, **_page(tmp_path)) as client:
        target = (await client.get("/manifest.webmanifest")).json()["share_target"]
        assert target["action"] == "/_karu/pwa/share"  # not "/", where the app has forms too
        assert (target["method"], target["enctype"]) == ("POST", "multipart/form-data")
        assert target["params"]["files"] == [{"name": "files", "accept": ["image/*", ".pdf"]}]
        worker = (await client.get("/sw.js")).text
        assert '"share":{"at":"/_karu/pwa/share","opens":"/"}' in worker
        assert "formData()" in worker
        assert "pwa-share.js" in (await client.get("/")).text
        (await client.post("/", files={"files": b"x"})).assert_status(405)
        (await client.post("/_karu/pwa/share", files={"files": b"x"})).assert_not_found()


async def test_the_manifest_and_offline_page_follow_the_language_of_the_page(tmp_path: Any) -> None:
    messages = tmp_path / "ar" / "LC_MESSAGES"
    messages.mkdir(parents=True)
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    (messages / "messages.po").write_text(header + 'msgid "Orders"\nmsgstr "الطلبات"\n', "utf-8")
    (messages / "karu.po").write_text(
        header + 'msgid "You are offline"\nmsgstr "أنت غير متصل"\n', "utf-8"
    )
    async with _client(locales_path=str(tmp_path)) as client:
        manifest = await client.get("/manifest.webmanifest?lang=ar")
        assert manifest.json()["name"] == "الطلبات"
        assert (manifest.json()["lang"], manifest.json()["dir"]) == ("ar", "rtl")
        page = await client.get("/offline?lang=ar")
        page.assert_see("أنت غير متصل")
        page.assert_see('dir="rtl"')
        unknown = await client.get("/manifest.webmanifest?lang=xx")
        assert unknown.json()["lang"] == "en"


def _chunks(png: bytes) -> dict[bytes, bytes]:
    """The parts of a PNG, whose checksums must be right."""
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    found, at = {}, 8
    while at < len(png):
        (length,) = struct.unpack_from("!I", png, at)
        kind, data = png[at + 4 : at + 8], png[at + 8 : at + 8 + length]
        assert struct.unpack_from("!I", png, at + 8 + length) == (zlib.crc32(kind + data),)
        found[kind] = data
        at += 12 + length
    return found


@pytest.mark.parametrize("name", ["Orders", "élan", "7th floor", "கரு", ""])
def test_drawn_icons_have_the_brands_colors(name: str) -> None:
    tokens = ThemeTokens(accent=ColorPair("#c00", "#fff"), on_accent=ColorPair("#00ff00", "#000"))
    icons = DrawnIcons.of(Brand(tokens=tokens), name)
    for size in ICON_SIZES:
        image = _chunks(icons.png(size))
        assert struct.unpack_from("!II", image[b"IHDR"]) == (size, size)
        assert (image[b"PLTE"][:3], image[b"PLTE"][-3:]) == (b"\xcc\0\0", b"\0\xff\0")
        silhouette = _chunks(icons.silhouette(size))
        assert (silhouette[b"tRNS"][0], silhouette[b"tRNS"][-1]) == (0, 255)
        assert set(silhouette[b"PLTE"]) == {255}


def test_drawn_icons_use_the_first_letter_and_fall_back() -> None:
    assert DrawnIcons.of(Brand(), "élan").letter == "E"
    assert DrawnIcons.of(Brand(), "கரு").letter == "mark"
    odd = ThemeTokens(accent="oklch(0.6 0.2 250)")
    assert DrawnIcons.of(Brand(tokens=odd), "a").background == "#0b6072"


async def test_the_offline_page_has_the_apps_icon_and_theme_color() -> None:
    async with _client() as client:
        page = (await client.get("/offline")).text
    head = page.partition("</head>")[0]
    for tag in ('rel="icon"', 'name="theme-color"', "/pwa.js?v="):
        assert tag in head
    assert page.count("/pwa.js?v=") == 1


async def test_the_worker_changes_with_what_it_keeps() -> None:
    async def version(**options: Any) -> str:
        async with _client(**options) as client:
            res = await client.get("/sw.js")
            res.assert_ok()
            assert res.headers["content-type"].startswith("text/javascript")
            assert res.headers["cache-control"] == "no-cache"
            settings = re.match(r"const karu = (.*);\n", res.text)
            assert settings is not None
            found = json.loads(settings[1])
            for url in found["shell"]:
                (await client.get(url)).assert_ok()
            return found["version"]

    first = await version()
    assert first == await version()
    assert first != await version(brand=Brand(name="Orders", tokens=ThemeTokens(accent="#123456")))
    assert first != await version(pwa=PWA(precache=("/static/logo.svg",)))


async def test_a_turned_off_app_only_serves_a_worker_that_removes_itself() -> None:
    async with _client(PWA(enabled=False)) as client:
        assert "unregister()" in (await client.get("/sw.js")).text
        (await client.get("/manifest.webmanifest")).assert_not_found()
        (await client.get("/offline")).assert_not_found()


async def test_the_offline_page_names_no_one_and_can_be_the_apps_own(tmp_path: Any) -> None:
    async with _client() as client:
        res = await client.get("/offline")
        res.assert_see("You are offline")
        assert "set-cookie" not in res.headers
        assert "vary" not in res.headers or "cookie" not in res.headers["vary"].lower()
    (tmp_path / "offline.html").write_text("<p>No signal, {{ brand.name }}</p>", "utf-8")
    async with _client(PWA(offline_view="offline"), views_path=str(tmp_path)) as client:
        (await client.get("/offline")).assert_see("No signal, Orders")


def _page(tmp_path: Any) -> dict[str, Any]:
    (tmp_path / "page.html").write_text("<head>{{ pwa_head() }}</head>", "utf-8")

    def show(_request: Request) -> Response:
        return view("page")

    async def handler(request: Request) -> Response:
        return show(request)

    return {
        "views_path": str(tmp_path),
        "routes": Routes(web=lambda router: router.get("/", handler)),
    }


async def test_pages_get_the_tags_only_when_it_is_on(tmp_path: Any) -> None:
    async with _client(**_page(tmp_path)) as client:
        res = await client.get("/")
        res.assert_see('<link rel="manifest" href="/manifest.webmanifest?lang=en">')
        res.assert_see('<meta name="apple-mobile-web-app-title" content="Orders">')
        res.assert_see('media="(prefers-color-scheme: dark)"')
        for url in re.findall(r'(?:href|src)="([^"]+)"', res.text):
            (await client.get(url)).assert_ok()
    for pwa in (None, PWA(enabled=False)):
        async with _client(pwa, **_page(tmp_path)) as client:
            assert (await client.get("/")).text == "<head></head>"


async def test_a_name_with_markup_is_escaped(tmp_path: Any) -> None:
    async with _client(brand=Brand(name='"><script>'), **_page(tmp_path)) as client:
        assert '"><script>' not in (await client.get("/")).text


async def test_an_icon_of_another_size_is_not_found() -> None:
    async with _client() as client:
        for name in ("icon-9999", "other-192", "..", "icon-192-512"):
            (await client.get(f"/_karu/icons/{name}.png")).assert_not_found()


def test_mistakes_stop_the_app_at_startup() -> None:
    with pytest.raises(ValueError, match="path of this site"):
        PWA(start_url="https://example.com/")
    with pytest.raises(ValueError, match="path of this site"):
        Shortcut("Away", "https://example.com/")
    with pytest.raises(ValueError, match="sizes"):
        AppIcon("/icon.png", "big")
    for action in ("https://example.com/", "/share?new=1", "share"):
        with pytest.raises(ValueError, match="share_target action"):
            ShareTarget(action)
    with pytest.raises(ValueError, match=r"image/\*"):
        ShareTarget("/share", files=("images",))
    with pytest.raises(TypeError, match="tuple"):
        ShareTarget("/share", files="image/*")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="ShareTarget"):
        PWA(share_target="/share")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="display"):
        PWA(display="window")  # ty: ignore[invalid-argument-type]
    with pytest.raises(StartupError, match="must be a PWA"):
        App(Options(pwa=lambda _config: "yes"))  # ty: ignore[invalid-argument-type]

    async def offline(_request: Request) -> Response:
        return html("")

    def web(router: Router) -> None:
        router.get("/offline", offline)

    with pytest.raises(StartupError, match="/offline"):
        App(Options(pwa=PWA(), routes=Routes(web=web)))


def _push_client(**choices: Any) -> TestClient:
    def web(router: Router) -> None:
        router.singleton("devices", push_subscriptions, only=("store", "destroy"))
        router.get("/", _head)

    async def _head(request: Request) -> Response:
        pwa = request.app.pwa
        assert pwa is not None
        return html(str(pwa.head()))

    return _client(PWA(push="/devices", **choices), routes=Routes(web=web), env=read_testing_env())


async def test_push_files_load_only_when_push_is_on() -> None:
    async with _client() as client:
        assert "push" not in (await client.get("/sw.js")).text
    async with _push_client() as client:
        worker = (await client.get("/sw.js")).text
        assert 'addEventListener("push"' in worker
        found = re.match(r"const karu = (.*);\n", worker)
        assert found is not None
        settings = json.loads(found[1])
        assert settings["push"]["name"] == "Orders"
        for name in ("icon", "badge"):
            (await client.get(settings["push"][name])).assert_ok()

        page = (await client.get("/")).text
        script = re.search(r'src="([^"]*pwa-push[^"]*)" data-push-url="/devices"', page)
        assert script is not None
        assert script[1] in settings["shell"]
        assert f'data-push-key="{client.app.push.public_key}"' in page
        (await client.get(script[1])).assert_ok()
        assert "pwa-push" not in (await client.get("/offline")).text


async def test_a_turned_off_app_has_no_push_script() -> None:
    async with _push_client(enabled=False) as client:
        assert client.app.pwa is not None
        assert "pwa-push" not in client.app.pwa.head()


def _rendered(source: str, tmp_path: Any, **options: Any) -> str:
    (tmp_path / "t.html").write_text(source, encoding="utf-8")
    return _client(views_path=str(tmp_path), **options).app.views.render("t")


def test_a_layout_without_icon_tags_gets_the_brands(tmp_path: Any) -> None:
    brand = Brand(name="Orders", favicon="/a.svg", apple_touch_icon="/a.png")
    source = "{{ pwa_head(brand=brand) }}"
    for pwa in (PWA(), None, PWA(enabled=False)):
        page = _rendered(source, tmp_path, pwa=pwa, brand=brand)
        assert page.count('rel="icon"') == page.count('rel="apple-touch-icon"') == 1
        assert '<link rel="icon" href="/a.svg" type="image/svg+xml">' in page
        assert ('rel="manifest"' in page) == (pwa is not None and pwa.enabled)


def test_without_icons_of_its_own_a_brand_gets_drawn_ones(tmp_path: Any) -> None:
    source = "{{ pwa_head(brand=brand) }}"
    page = _rendered(source, tmp_path)
    assert page.count('rel="icon"') == page.count('rel="apple-touch-icon"') == 1
    assert "/_karu/icons/icon-" in page
    assert _rendered(source, tmp_path, pwa=None) == ""


def test_icons_of_the_head_config_are_not_drawn_over(tmp_path: Any) -> None:
    head = HeadConfig(default_icons=(Icon(href="/own.ico"),))
    page = _rendered("{{ pwa_head() }}", tmp_path, head=head)
    assert 'rel="icon"' not in page
    assert 'rel="apple-touch-icon"' in page


async def test_the_tags_can_have_the_language_of_the_page(tmp_path: Any) -> None:
    messages = tmp_path / "es" / "LC_MESSAGES"
    messages.mkdir(parents=True)
    header = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    (messages / "messages.po").write_text(header + 'msgid "Orders"\nmsgstr "Pedidos"\n', "utf-8")
    (tmp_path / "t.html").write_text('{{ pwa_head(language="es") }}', encoding="utf-8")
    app = _client(views_path=str(tmp_path), locales_path=str(tmp_path)).app
    async with app.scope():
        page = app.views.render("t")
    assert "/manifest.webmanifest?lang=es" in page
    assert 'content="Pedidos"' in page


@pytest.mark.parametrize("pwa", [PWA(), None])
async def test_the_packages_pages_are_part_of_the_app(pwa: PWA | None, tmp_path: Any) -> None:
    packages = (
        AdminPackage(),
        PagesPackage(),
        ContentPackage(collections=(Collection(slug="news", label="News", path="/news"),)),
    )
    env = Env({"APP_ENV": "testing", "APP_KEY": "k" * 32, "DB_URL": "sqlite+aiosqlite://"})
    options = {"packages": packages, "users": ModelUsers(_Member), "env": env}
    async with _client(pwa, **options) as client, client.refresh_database():
        for path in ("/admin/setup", "/builder/login", "/content-studio/login", "/news"):
            page = await client.get(path)
            page.assert_ok()
            assert ('rel="manifest"' in page.text) == (pwa is not None), path
            if path == "/news":
                assert "private" not in page.headers.get("cache-control", "")


def test_a_missing_offline_view_stops_the_start() -> None:
    with pytest.raises(StartupError, match="nowhere"):
        App(Options(pwa=PWA(offline_view="nowhere")))


def test_only_a_drawing_has_any_size() -> None:
    with pytest.raises(ValueError, match="svg"):
        AppIcon("/static/icon.svg", "any")


async def test_an_svg_icon_leaves_the_home_screen_icon_to_karu() -> None:
    svg = AppIcon("/static/icon.svg", "any", type="image/svg+xml")

    async def home(_request: Request) -> Response:
        assert client.app.pwa is not None
        return html(str(client.app.pwa.head()))

    def web(router: Router) -> None:
        router.get("/", home)

    routes = Routes(web=web)
    async with _client(PWA(icons=(svg,)), routes=routes) as client:
        assert "/_karu/icons/icon-192.png" in (await client.get("/")).text


async def test_the_worker_changes_with_the_offline_page(tmp_path: Any) -> None:
    async def worker(text: str) -> str:
        (tmp_path / "offline.html").write_text(text, "utf-8")
        async with _client(PWA(offline_view="offline"), views_path=str(tmp_path)) as client:
            return (await client.get("/sw.js")).text

    before = await worker("No connection")
    assert await worker("No connection") == before
    assert await worker("Come back later") != before
