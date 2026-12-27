"""What an app with ``Options(pwa=...)`` serves: manifest, service worker, icons, offline page."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Sequence
from contextlib import nullcontext
from functools import cached_property
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from markupsafe import Markup

from karu._internal.errors import ForbiddenError, NotFoundError
from karu._internal.json import encode_client_json
from karu._internal.response_hooks import add_response_hook
from karu._internal.scope import current_unit
from karu.config.env import is_production_env
from karu.i18n._translate import current_locale, tr, use_locale
from karu.pwa.config import PWA
from karu.pwa.icons import ICON_SIZES, DrawnIcons
from karu.pwa.manifest import SHARE_PATH, app_names, build_manifest
from karu.pwa.notice import notice_script, push_texts
from karu.pwa.owner import logout_cookies, owner_marks, server_time, session_print, signed_in_key
from karu.pwa.session import SESSION_PATH, MountedPwa, PageSession
from karu.session._encrypt import queue_readable_cookie
from karu.session.middleware import (
    EncryptCookies,
    StartSession,
    has_unread_session,
    leave_session_alone,
)
from karu.web._page import built_in_page
from karu.web.asgi import mark_private
from karu.web.request import Request
from karu.web.response import Response, html, json_response

if TYPE_CHECKING:
    from karu.app import App
    from karu.brand.models import Brand
    from karu.routing.router import Router

__all__ = [
    "ASSETS_DIR",
    "ASSET_NAMESPACE",
    "PwaRuntime",
    "check_push_key",
    "check_push_route",
    "mount_pwa_routes",
    "resolve_pwa",
]

ASSETS_DIR: Final = Path(__file__).parent / "assets"
ASSET_NAMESPACE: Final = "karu-pwa"
MANIFEST_PATH: Final = "/manifest.webmanifest"
WORKER_PATH: Final = "/sw.js"  # at the root, because a worker only sees what is below it
OFFLINE_PATH: Final = "/offline"
ICON_PATH: Final = "/_karu/icons"
CLIENT_FILES: Final = ("pwa.js", "pwa-queue.js", "pwa-correct.js")
NOTICE_FILES: Final = ("pwa-notice.js", "pwa-notice.css")
SHARE_FILE: Final = "pwa-share.js"  # only for an app that takes files
WORKER_FILES: Final = ("sw.js", "sw-store.js", "sw-queue.js")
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


def check_push_key(config: Any) -> list[Exception]:
    """``PWA(push=...)`` signs and encrypts with ``APP_KEY``, already in the ``<head>`` of pages.

    In production only the server and workers need it, which check that themselves.
    """
    if config.app.key.get_secret_value().strip() or is_production_env(config.app.env):
        return []
    return [ValueError("PWA(push=...) needs APP_KEY, which is not set. Run `karu key:generate`.")]


def check_push_route(path: str, routes: Sequence[Any]) -> list[Exception]:
    """``PWA(push=path)`` needs the two routes that the script in the page calls."""
    found = {m for route in routes if route.pattern.raw == path for m in route.methods}
    if found >= {"POST", "DELETE"}:
        return []
    return [
        ValueError(
            f"PWA(push={path!r}) needs routes for POST and DELETE at that path. Add router."
            "singleton('push-subscriptions', push_subscriptions, only=('store', 'destroy')) with "
            "karu.pwa.push_subscriptions, behind Authenticate()."
        )
    ]


class PwaRuntime:
    """An app's ``PWA`` with the parts that are made from the brand."""

    def __init__(self, app: App, mounted: MountedPwa) -> None:
        self._app = app
        self.pwa = mounted.pwa
        self._session = mounted.session

    @cached_property
    def icons(self) -> DrawnIcons:
        return DrawnIcons.of(self._app.brand, self.pwa.name or self._app.brand.name)

    @cached_property
    def _icon_digest(self) -> str:
        return self.icons.digest

    @property
    def _push(self) -> str | None:
        return self.pwa.push if self.pwa.enabled else None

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
        are written here. ``language`` is the page's, when it isn't the visitor's.

        On a page with a session, the tags also say whose page it is, and the response becomes
        ``private``. On a ``shareable()`` page, and on one without a session, they are the same
        for everyone.
        """
        tags = self._tags(brand, language)
        if self._push:
            source = escape(self.asset_url("pwa-push.js"))
            with use_locale(language) if language else nullcontext():
                texts = push_texts()
            session = self._app.config.session
            domain = f"; Domain={session.domain}" if session.domain else ""
            tags.append(
                f'<script src="{source}" data-push-url="{escape(self._push)}" '
                f'data-push-key="{escape(self._app.push.public_key)}" '
                f'data-push-texts="{texts}" '
                f'data-push-cookie="Path={escape(str(session.path) + domain)}" defer></script>'
            )
        return Markup("\n".join(filter(None, tags)))  # noqa: S704

    def _tags(self, brand: Brand | None = None, language: str | None = None) -> list[str]:
        shown = brand or self._app.brand
        with use_locale(language) if language else nullcontext():
            _, short_name = app_names(self.pwa, self._app.brand)
            lang = current_locale()
            notice = notice_script(*map(self.asset_url, NOTICE_FILES))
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
        tags.append(self._owner_tag())
        tags.append(self.script())
        if self.pwa.form_notice:
            tags.append(notice)
        return tags

    def _owner_tag(self) -> str:
        """Say whose page this is, for the forms it keeps. A page for everyone doesn't say it.

        Without ``content``, it can't be told, or the worker would ask about another session. A
        form of such a page is not kept, but stays filled in.
        """
        unit = current_unit()
        request = unit.request if unit is not None else None
        if unit is None or request is None or request.session is None or request.is_shareable:
            return ""
        add_response_hook(unit, mark_private)
        known = self._session is not None and self._session.is_of_this_request()
        key = signed_in_key(request) if known else None
        content = "" if key is None else f' content="{owner_marks(self._app, key)[0]}"'
        login = session_print(request.session)
        return f'<meta name="karu-user"{content} data-session="{login}" data-at="{server_time()}">'

    def forget_forms(self, user_key: str) -> None:
        """Have the browser delete what it keeps for this user, who has just logged out."""
        if self.pwa.enabled:
            for cookie in logout_cookies(self._app, user_key):
                queue_readable_cookie(cookie)

    @property
    def _takes_files(self) -> bool:
        return self.pwa.share_target is not None and bool(self.pwa.share_target.files)

    def _client_files(self) -> tuple[str, ...]:
        return (*CLIENT_FILES, SHARE_FILE) if self._takes_files else CLIENT_FILES

    def script(self) -> str:
        return "\n".join(
            f'<script src="{escape(self.asset_url(name))}" data-worker="{WORKER_PATH}" defer>'
            "</script>"
            for name in self._client_files()
        )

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
        names = (*WORKER_FILES, "sw-share.js") if self._takes_files else WORKER_FILES
        script = "\n".join((ASSETS_DIR / name).read_text("utf-8") for name in names)
        settings: dict[str, Any] = {
            "offline": OFFLINE_PATH,
            "session": self._session.path if self._session is not None else SESSION_PATH,
            "shell": [
                self._app.theme_stylesheet.url,
                *(self.asset_url(name) for name in self._client_files()),
                *(self.asset_url(name) for name in NOTICE_FILES if self.pwa.form_notice),
                self.icon_url(f"icon-{ICON_SIZES[0]}"),
            ],
            "precache": list(self.pwa.precache),
        }
        if self._takes_files and self.pwa.share_target is not None:
            settings["share"] = {"at": SHARE_PATH, "opens": self.pwa.share_target.action}
        if self._push:
            script += "\n" + (ASSETS_DIR / "sw-push.js").read_text(encoding="utf-8")
            settings["shell"].append(self.asset_url("pwa-push.js"))
            settings["push"] = {
                "name": self.pwa.name or self._app.brand.name,
                "icon": self.icon_url(f"icon-{ICON_SIZES[0]}"),
                "badge": self.icon_url(f"mono-{ICON_SIZES[0]}"),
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
            # Without the push script: the key in a kept page can be an old one.
            head=Markup("\n".join(filter(None, self._tags()))),  # noqa: S704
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


async def _session(request: Request) -> Response:
    """Tell the worker who is signed in and with which CSRF token.

    A login and a logout replace the token. So a form sent with this one is refused if somebody
    else has signed in meanwhile.

    The browser may be on a page with another session, and both sessions put their token in the
    ``XSRF-TOKEN`` cookie. So cookies are only sent when this request has changed the session.
    """
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise ForbiddenError
    app, session = request.app, request.session
    if session is None or has_unread_session(request):
        return _unknown()
    if app.users is not None:
        await _check_login(app.session_guard, request)
    if (key := signed_in_key(request)) is None:
        return _unknown()
    answer = {
        "owners": owner_marks(app, key),
        "token": session.token(),
        "session": session_print(session),
        "at": server_time(),
    }
    if session.is_stored and not session.is_dirty:
        leave_session_alone()
    session.reflash()  # messages are for the next page
    return json_response(answer).with_header("Cache-Control", "no-store")


async def _check_login(guard: Any, request: Request) -> None:
    """Drop a login that a new password has ended, and use the remember cookie if there is none.

    A login of another guard stays: the remember cookie of this one must not take its place.
    """
    await guard._session_user(request)
    if guard._session_user_key(request) is None:
        await guard.authenticate_request(request)


def _unknown() -> Response:
    """Say that it can't be told who asks, which is not the same as a guest.

    The next page that the visitor opens gives them a new session, if theirs is really over.
    """
    leave_session_alone()
    answer = json_response({"message": "Your session could not be read."}, status=409)
    return answer.with_header("Cache-Control", "no-store")


def mount_pwa_routes(router: Router, pwa: PWA, session: PageSession | None) -> None:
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
    if pwa.enabled and session is not None:
        path = session.path
        bare = router.stack("bare").without(EncryptCookies, StartSession)
        bare.middleware(*session.middleware).group(
            lambda group: group.get(path, _session).openapi(include_in_schema=False)
        )
