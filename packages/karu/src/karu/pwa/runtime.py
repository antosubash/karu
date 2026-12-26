"""What an app with ``Options(pwa=...)`` serves: manifest, service worker, icons, offline page."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from functools import cached_property
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from markupsafe import Markup

from karu._internal.errors import NotFoundError
from karu._internal.json import encode_client_json
from karu.i18n._translate import current_locale, tr, use_locale
from karu.pwa.config import PWA
from karu.pwa.icons import ICON_SIZES, DrawnIcons
from karu.pwa.manifest import app_names, build_manifest
from karu.web._page import built_in_page
from karu.web.request import Request
from karu.web.response import Response, html

if TYPE_CHECKING:
    from karu.app import App
    from karu.brand.models import Brand
    from karu.routing.router import Router

__all__ = ["ASSETS_DIR", "ASSET_NAMESPACE", "PwaRuntime", "mount_pwa_routes", "resolve_pwa"]

ASSETS_DIR: Final = Path(__file__).parent / "assets"
ASSET_NAMESPACE: Final = "karu-pwa"
MANIFEST_PATH: Final = "/manifest.webmanifest"
WORKER_PATH: Final = "/sw.js"  # at the root, because a worker only sees what is below it
OFFLINE_PATH: Final = "/offline"
ICON_PATH: Final = "/_karu/icons"
_FOREVER: Final = "public, max-age=31536000, immutable"


def brand_icon_tags(brand: Brand) -> list[str]:
    """The ``<link>`` tags of the brand's own icons."""
    tags = []
    for icon in brand.icons():
        attrs = {"rel": icon.rel, "href": icon.href, "sizes": icon.sizes, "type": icon.type}
        text = " ".join(f'{name}="{escape(value)}"' for name, value in attrs.items() if value)
        tags.append(f"<link {text}>")
    return tags


def resolve_pwa(options: Any, config: Any) -> PWA | None:
    """Return ``Options.pwa``, called with the config if it is a function."""
    chosen = options.pwa
    if callable(chosen):
        chosen = chosen(config)
    if chosen is not None and not isinstance(chosen, PWA):
        kind = type(chosen).__name__
        raise TypeError(f"Options.pwa must be a PWA or callable returning PWA, got {kind}.")
    return chosen


class PwaRuntime:
    """An app's ``PWA`` with the parts that are made from the brand."""

    def __init__(self, app: App, pwa: PWA) -> None:
        self._app = app
        self.pwa = pwa

    @cached_property
    def icons(self) -> DrawnIcons:
        return DrawnIcons.of(self._app.brand, self.pwa.name or self._app.brand.name)

    @cached_property
    def _icon_digest(self) -> str:
        return self.icons.digest

    def icon_url(self, name: str) -> str:
        return f"{ICON_PATH}/{name}.png?v={self._icon_digest}"

    def asset_url(self, name: str) -> str:
        return self._app.vendor_assets.asset_url(ASSET_NAMESPACE, name)

    def _touch_icon(self) -> str:
        """The home screen icon of iPhones, which must be a PNG."""
        own = [i for i in self.pwa.icons if i.type == "image/png" and "any" in i.purpose.split()]
        if not own:
            return self.icon_url(f"icon-{ICON_SIZES[0]}")
        return max(own, key=lambda icon: int(icon.sizes.split()[-1].partition("x")[0] or 0)).src

    def head(self, *, brand: Brand | None = None, language: str | None = None) -> Markup:
        """The tags for ``<head>``. Without them, pages work as before but can't be installed.

        ``brand`` is for a layout without icon tags of its own, such as a package's: its icons
        are written here. ``language`` is the page's, when it isn't the visitor's. Nothing here
        depends on who asks, so a cached page stays the same for everyone.
        """
        shown = brand or self._app.brand
        with use_locale(language) if language else nullcontext():
            _, short_name = app_names(self.pwa, self._app.brand)
            lang = current_locale()
        tags = [
            f'<link rel="manifest" href="{MANIFEST_PATH}?lang={escape(lang)}">',
            f'<meta name="apple-mobile-web-app-title" content="{escape(short_name)}">',
        ]
        if brand:
            tags += brand_icon_tags(brand)
            have = {icon.rel for icon in brand.icons()}
        else:
            # ``head()`` writes these: a drawn icon after them would win over them.
            own = (*self._app.head_config.default_icons, *self._app.brand.icons())
            have = {icon.rel for icon in own}
        if "icon" not in have:
            tags.append(f'<link rel="icon" type="image/png" href="{escape(self._touch_icon())}">')
        if "apple-touch-icon" not in have:
            tags.append(f'<link rel="apple-touch-icon" href="{escape(self._touch_icon())}">')
        for color in shown.theme_colors():
            media = f' media="{escape(color.media)}"' if color.media else ""
            tags.append(f'<meta name="theme-color" content="{escape(color.color)}"{media}>')
        tags.append(self.script())
        return Markup("\n".join(tags))  # noqa: S704

    def script(self) -> str:
        source = escape(self.asset_url("pwa.js"))
        return f'<script src="{source}" data-worker="{WORKER_PATH}" defer></script>'

    def manifest(self) -> bytes:
        return encode_client_json(build_manifest(self.pwa, self._app.brand, icon_url=self.icon_url))

    def worker(self) -> str:
        """The service worker, made once, or for each request in debug mode.

        A change to it, to its settings or to the offline page makes browsers install it anew.
        """
        if self._app.config.app.debug:
            return self._make_worker()
        return self._worker

    @cached_property
    def _worker(self) -> str:
        return self._make_worker()

    def _make_worker(self) -> str:
        if not self.pwa.enabled:
            return (ASSETS_DIR / "sw-remove.js").read_text(encoding="utf-8")
        script = (ASSETS_DIR / "sw.js").read_text(encoding="utf-8")
        settings = {
            "offline": OFFLINE_PATH,
            "shell": [
                self._app.theme_stylesheet.url,
                self.asset_url("pwa.js"),
                self.icon_url(f"icon-{ICON_SIZES[0]}"),
            ],
            "precache": list(self.pwa.precache),
        }
        digest = hashlib.sha256(encode_client_json(settings) + script.encode())
        for locale in self._app.translations.locales:
            with use_locale(locale):
                digest.update(self.offline_page().body)
        settings["version"] = digest.hexdigest()[:12]
        return f"const karu = {encode_client_json(settings).decode()};\n\n{script}"

    def offline_page(self) -> Response:
        if self.pwa.offline_view is not None:
            return html(self._app.views.render(self.pwa.offline_view))
        title = tr("You are offline")
        text = tr("This page needs a connection. It opens by itself when you are back online.")
        return built_in_page(
            title,
            f"<h1>{escape(title)}</h1><p>{escape(text)}</p>"
            # Karu's worker shows this page at the address that was asked for.
            f'<nav data-pwa-retry><a href="">{escape(tr("Try again"))}</a></nav>',
            app=self._app,
            head=self.head(),
        )


def _runtime(request: Request) -> PwaRuntime:
    runtime = request.app.pwa if request.app is not None else None
    if runtime is None:
        raise NotFoundError
    return runtime


def _in_language(answer: Callable[[Request], Response]) -> Callable[[Request], Awaitable[Response]]:
    """Answer in the language of ``?lang=``, and never from who the visitor is."""

    async def handler(request: Request) -> Response:
        request.same_for_everyone()
        with use_locale(request.query_params.get("lang")):
            return answer(request).with_header("Cache-Control", "no-cache")

    return handler


def _manifest(request: Request) -> Response:
    return Response(body=_runtime(request).manifest(), media_type="application/manifest+json")


def _offline(request: Request) -> Response:
    return _runtime(request).offline_page()


async def _worker(request: Request) -> Response:
    request.same_for_everyone()
    return Response(
        body=_runtime(request).worker().encode(),
        media_type="text/javascript; charset=utf-8",
    ).with_header("Cache-Control", "no-cache")


async def _icon(request: Request) -> Response:
    request.same_for_everyone()
    kind, _, size = request.path_value("name").removesuffix(".png").partition("-")
    if kind not in ("icon", "mono") or size not in {str(known) for known in ICON_SIZES}:
        raise NotFoundError
    icons = _runtime(request).icons
    draw = icons.png if kind == "icon" else icons.silhouette
    current = request.query_params.get("v") == icons.digest
    return Response(body=draw(int(size)), media_type="image/png").with_header(
        "Cache-Control", _FOREVER if current else "no-cache"
    )


def mount_pwa_routes(router: Router, pwa: PWA) -> None:
    """Add the addresses that browsers ask for. A turned off ``pwa`` keeps only the worker."""
    routes: dict[str, Any] = {WORKER_PATH: _worker}
    if pwa.enabled:
        routes |= {
            MANIFEST_PATH: _in_language(_manifest),
            OFFLINE_PATH: _in_language(_offline),
            f"{ICON_PATH}/{{name}}": _icon,
        }

    def register(bare: Router) -> None:
        for path, handler in routes.items():
            bare.get(path, handler).openapi(include_in_schema=False)

    router.stack("bare").group(register)
