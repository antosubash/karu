"""The other languages of a published page: links for readers, and ``hreflang`` for crawlers.

Pages with the same slug are versions of each other. With ``mount_homepage``, the homepages of the
languages are versions of each other instead, whatever their slugs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from babel import Locale, UnknownLocaleError
from karu import db, services_of

from karu_pages.models import Page
from karu_pages.settings import Settings
from karu_pages.urls import on_app_url, page_url_path


@dataclass(frozen=True, slots=True)
class Version:
    """One language of a page."""

    locale: str
    name: str
    """The language's name for itself, such as ``Deutsch``."""
    url: str
    """Where a reader goes. It names the language, so the browser's one doesn't win."""
    address: str
    """The ``hreflang`` address, or ``""`` for a page that search engines are not told about."""


async def page_versions(page: Page) -> tuple[Version, ...]:
    """Return ``page`` in every language it is published in, or nothing when it has only one."""
    settings = services_of(Settings)
    homepage = bool(page.is_homepage) and settings.mount_homepage
    if homepage:
        same = (Page.is_homepage.is_(True),)
    elif settings.mount_homepage:
        # A homepage lists the homepages only, so it is not listed by a slug either.
        same = (Page.slug == page.slug, Page.is_homepage.is_(False))
    else:
        same = (Page.slug == page.slug,)
    stmt = (
        Page.published()
        .where(*same, Page.locale != page.locale)
        .order_by(Page.id)
        .with_only_columns(
            Page.locale, Page.slug, Page.is_homepage, Page.noindex, Page.canonical_url
        )
    )
    async with db.session(read_only=True) as session:
        others = (await session.execute(stmt)).all()

    # The page itself first: a preview of a draft links the published versions beside it.
    by_locale: dict[str, Any] = {page.locale: page}
    for other in others:
        by_locale.setdefault(other.locale, other)
    if len(by_locale) < 2:
        return ()

    versions = []
    for locale, version in sorted(by_locale.items()):
        path = page_url_path(version.slug, locale=locale, is_homepage=bool(version.is_homepage))
        if path is None:
            return ()
        address = on_app_url(path)
        # A page that points search engines elsewhere is not one of the versions for them.
        if version.noindex or version.canonical_url not in ("", address):
            address = ""
        if locale == settings.default_locale:
            path = f"{path}?{urlencode({'locale': locale})}"
        versions.append(Version(locale, _language_name(locale), path, address))
    return tuple(versions)


def _language_name(locale: str) -> str:
    try:
        name = Locale.parse(locale, sep="-").get_display_name()
    except (ValueError, UnknownLocaleError):
        name = None
    return name[:1].upper() + name[1:] if name else locale
