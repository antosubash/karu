"""What search engines and link previews read from a public page, and its language links."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import datetime

from babel import Locale, UnknownLocaleError
from karu.head import Head, jsonld
from karu.head.guard import guard_url
from karu_pages.urls import on_app_url

from karu_content.models import ContentEntry

#: One language of a page: its code, its full address and its own name.
type Language = tuple[str, str, str]


def language_name(code: str) -> str:
    """Return what the language calls itself, such as ``Deutsch``, or else its code."""
    try:
        name = Locale.parse(code, sep="-").get_display_name()
    except (UnknownLocaleError, ValueError):
        return code
    return f"{name[0].upper()}{name[1:]}" if name else code


def _one_line(text: str) -> str:
    """Return ``text`` as the head takes it: a summary or a title may hold line breaks."""
    return "".join(c for c in " ".join(text.split()) if unicodedata.category(c) != "Cc")


def _image_url(source: str) -> str:
    if source.startswith("/") and not source.startswith("//"):
        source = on_app_url(source)
    try:
        return guard_url(source)
    except ValueError:  # an address stored before it was checked
        return ""


def _shared(
    title: str, description: str, url: str, languages: Sequence[Language], site: str
) -> Head:
    title, description, site = _one_line(title), _one_line(description), _one_line(site)
    head = Head().og("title", title).og("site_name", site)
    if description:
        head = head.description(description).og("description", description)
    if url:
        head = head.canonical(url).og("url", url)
    for code, address, _name in languages:
        head = head.link("alternate", address, hreflang=code)
    return head


def entry_head(
    entry: ContentEntry,
    *,
    url: str,
    site: str,
    author: str,
    languages: Sequence[Language],
) -> Head:
    """Return the head of an entry's page: a description, Open Graph, Twitter and JSON-LD."""
    head = _shared(entry.title, entry.summary, url, languages, site).og("type", "article")
    image = _image_url(entry.cover_image) if entry.cover_image else ""
    if image:
        head = head.image(image, alt=_one_line(entry.title))
    head = head.twitter("card", "summary_large_image" if image else "summary")

    def moment(value: datetime | None) -> str | None:
        return value.isoformat() if value is not None else None

    return head.json_ld(
        jsonld.article(
            entry.title,
            url=url,
            description=entry.summary or None,
            image=image or None,
            date_published=moment(entry.published_at),
            date_modified=moment(entry.updated_at),
            author=author or None,
            publisher={"@type": "Organization", "name": site},
        )
    )


def list_head(
    title: str,
    *,
    description: str,
    url: str,
    site: str,
    languages: Sequence[Language],
) -> Head:
    """Return the head of a collection's list."""
    head = _shared(title, description, url, languages, site).og("type", "website")
    return head.twitter("card", "summary")
