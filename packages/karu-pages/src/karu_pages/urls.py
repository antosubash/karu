"""URL and route parameter helpers for ``karu-pages`` routes."""

from __future__ import annotations

from urllib.parse import urlencode, urlsplit

from karu import require_app, services_of
from karu.db import NotFoundError
from karu.web import Request

from karu_pages.models import Page
from karu_pages.settings import Settings

_MAX_INT64 = (1 << 63) - 1


def address(route: str, *params: object, **named: object) -> str:
    """Return the path of ``pages.<route>``, without the host."""
    return require_app("karu_pages").urls.route_path(f"pages.{route}", *params, **named)


def login_address() -> str:
    """Return where to send an unauthenticated visitor to the builder."""
    return address("login")


def public_address(slug: str, *, locale: str | None = None) -> str | None:
    """Return the public URL path for ``slug`` (with optional non-default ``?locale=``)."""
    settings = services_of(Settings)
    if settings.public_path is None:
        return None
    path = address("public.show", slug)
    if locale and locale != settings.default_locale:
        return f"{path}?{urlencode({'locale': locale})}"
    return path


def page_url_path(slug: str, *, locale: str | None = None, is_homepage: bool = False) -> str | None:
    """Return the public URL path for a page's slug, locale, and homepage flag."""
    settings = services_of(Settings)
    if is_homepage and settings.mount_homepage:
        if locale and locale != settings.default_locale:
            return f"/?{urlencode({'locale': locale})}"
        return "/"
    return public_address(slug, locale=locale)


def page_public_url(page: Page) -> str | None:
    """Return the public URL for ``page``, accounting for homepage mounting and locale."""
    return page_url_path(page.slug, locale=page.locale, is_homepage=bool(page.is_homepage))


def full_address(page: Page) -> str:
    """Return the public URL of ``page`` on the host of ``APP_URL``, or ``""`` without one.

    Not on the host of the request: caches and search engines keep the address for everyone.
    """
    return on_app_url(page_public_url(page))


def on_app_url(path: str | None) -> str:
    """Return the URL of a page's public ``path`` on the host of ``APP_URL``."""
    if not path:
        return ""
    root = require_app("karu_pages").urls.root
    base = urlsplit(root).path
    # A route's path starts with the one of APP_URL already, but the homepage's "/" doesn't.
    return f"{root}{path.removeprefix(base) if path.startswith(f'{base}/') else path}"


def preview_mark(page: Page) -> str:
    """Return what a preview link names ``page`` with, besides its id."""
    return page.created_at.isoformat() if page.created_at else ""


def admin_path(request: Request) -> str:
    """Return the mounted admin dashboard URL when ``AdminPackage`` is installed, else ``""``."""
    return _mounted_path(request, "admin.dashboard")


def studio_path(request: Request) -> str:
    """Return the content studio's URL when ``ContentPackage`` is installed, else ``""``."""
    # An app can have a ``content.index`` of its own, but hardly the studio's session check too.
    if not request.app.urls.has("content.session.show"):
        return ""
    return _mounted_path(request, "content.index")


def _mounted_path(request: Request, name: str) -> str:
    try:
        return request.app.urls.route_path(name)
    except KeyError:  # no such route, or one that needs parameters we don't have
        return ""


def parse_positive_int64(request: Request, param: str, not_found_message: str) -> int:
    """Parse a positive signed 64-bit integer path parameter or raise ``NotFoundError``."""
    try:
        val = request.path_int(param)
    except ValueError as exc:
        raise NotFoundError(not_found_message) from exc
    if val < 1 or val > _MAX_INT64:
        raise NotFoundError(not_found_message)
    return val
