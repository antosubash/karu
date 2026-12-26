"""URL and route parameter helpers for ``karu-content``."""

from __future__ import annotations

from urllib.parse import urlencode

from karu import require_app, services_of
from karu_pages.urls import parse_positive_int64

from karu_content.collections import Collection
from karu_content.models import ContentEntry
from karu_content.settings import Settings

__all__ = [
    "absolute_url",
    "address",
    "collection_index_url",
    "entry_absolute_url",
    "entry_public_url",
    "login_address",
    "parse_positive_int64",
]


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


def entry_absolute_url(
    entry: ContentEntry, collection: Collection | None = None, *, locale: str = ""
) -> str | None:
    """Return the full public URL for ``entry``, including host.

    ``locale`` names a translation of the entry instead of the entry itself.
    """
    settings = services_of(Settings)
    col = collection or settings.collection(entry.collection_slug)
    if col is None:
        return None
    url = absolute_url(f"public.{col.slug}.show", entry.slug)
    locale = locale or entry.locale
    if locale and locale != settings.default_locale:
        return f"{url}?{urlencode({'locale': locale})}"
    return url
