"""URL and route parameter helpers for ``karu-content``."""

from __future__ import annotations

import unicodedata
from urllib.parse import urlencode

from karu import require_app, services_of
from karu.strings import slug
from karu_pages.urls import parse_positive_int64

from karu_content.collections import Collection
from karu_content.models import ContentEntry
from karu_content.settings import Settings

__all__ = [
    "absolute_url",
    "address",
    "clean_slug",
    "collection_index_url",
    "entry_absolute_url",
    "entry_public_url",
    "entry_url",
    "login_address",
    "lookup_slug",
    "parse_positive_int64",
]


def clean_slug(raw: str, limit: int = 180) -> str:
    """Return ``raw`` as the slug of an entry or a tag: any script, at most ``limit`` characters."""
    return slug(raw, allow_unicode=True)[:limit].rstrip("-")


def lookup_slug(raw: str) -> str:
    """Return the slug in a request in the form it is stored in (Unicode NFC)."""
    return unicodedata.normalize("NFC", raw.strip())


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


def entry_url(collection: str, slug: str, *, locale: str = "") -> str:
    """Return the public path of the entry at ``slug`` in ``locale``, for links in an app's pages.

    Without ``locale`` it is the default language. It doesn't look whether the entry exists.
    """
    settings = services_of(Settings)
    if settings.collection(collection) is None:
        raise ValueError(f"{collection!r} is not a content collection.")
    path = address(f"public.{collection}.show", slug)
    if locale and locale != settings.default_locale:
        return f"{path}?{urlencode({'locale': locale})}"
    return path


def entry_public_url(entry: ContentEntry, collection: Collection | None = None) -> str | None:
    """Return the public URL path for ``entry``, or ``None`` if its collection is unconfigured."""
    col = collection or services_of(Settings).collection(entry.collection_slug)
    return None if col is None else entry_url(col.slug, entry.slug, locale=entry.locale)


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
