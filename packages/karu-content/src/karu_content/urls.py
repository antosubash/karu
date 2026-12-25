"""URL and route parameter helpers for ``karu-content``."""

from __future__ import annotations

from urllib.parse import urlencode

from karu import require_app, services_of
from karu.db import NotFoundError
from karu.web import Request

from karu_content.collections import Collection
from karu_content.models import ContentEntry
from karu_content.settings import Settings

_MAX_INT64 = (1 << 63) - 1


def address(route: str, *params: object, **named: object) -> str:
    """Return the path of ``content.<route>``, without the host."""
    return require_app("karu_content").urls.route_path(f"content.{route}", *params, **named)


def absolute_url(route: str, *params: object, **named: object) -> str:
    """Return the full URL of ``content.<route>`` including host."""
    return require_app("karu_content").urls.route(f"content.{route}", *params, **named)


def login_address() -> str:
    """Return where to send an unauthenticated visitor to the content studio."""
    return address("login")


def collection_index_url(collection: Collection) -> str:
    """Return the public index path for ``collection``."""
    return address(f"public.{collection.slug}.index")


def entry_public_url(entry: ContentEntry, collection: Collection | None = None) -> str | None:
    """Return the public URL path for ``entry``, or ``None`` if its collection is unconfigured."""
    settings = services_of(Settings)
    col = collection or settings.collection(entry.collection_slug)
    if col is None:
        return None
    path = address(f"public.{col.slug}.show", entry.slug)
    if entry.locale and entry.locale != settings.default_locale:
        return f"{path}?{urlencode({'locale': entry.locale})}"
    return path


def entry_absolute_url(entry: ContentEntry, collection: Collection | None = None) -> str | None:
    """Return the full public URL for ``entry``, including host."""
    settings = services_of(Settings)
    col = collection or settings.collection(entry.collection_slug)
    if col is None:
        return None
    url = absolute_url(f"public.{col.slug}.show", entry.slug)
    if entry.locale and entry.locale != settings.default_locale:
        return f"{url}?{urlencode({'locale': entry.locale})}"
    return url


def parse_positive_int64(request: Request, param: str, not_found_message: str) -> int:
    """Parse a positive signed 64-bit integer path parameter or raise ``NotFoundError``."""
    try:
        val = request.path_int(param)
    except ValueError as exc:
        raise NotFoundError(not_found_message) from exc
    if val < 1 or val > _MAX_INT64:
        raise NotFoundError(not_found_message)
    return val
