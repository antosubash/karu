"""The languages of entries: what the studio offers, and what public pages show."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from karu import services_of
from karu.i18n import use_locale
from karu.web import Request
from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.forms import in_language

from karu_content.models import ContentEntry
from karu_content.settings import Settings


def asked_locale(request: Request) -> str:
    """Return the language named by ``?locale=``, or ``""``."""
    named = normalize_locale(request.query_params.get("locale", ""), default="")
    return named if is_valid_locale(named) else ""


async def listing_locale(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    collection_slug: str,
    wanted: str,
) -> str | None:
    """Return the language to list for a reader of ``wanted``.

    It is ``wanted`` once the collection has something published in it, else the default
    language, and ``None``, for all of them, when it has neither.
    """
    default = services_of(Settings).default_locale
    for locale in dict.fromkeys((normalize_locale(wanted, default=default), default)):
        stmt = ContentEntry.published(collection_slug=collection_slug, locale=locale)
        if await session.scalar(stmt.with_only_columns(ContentEntry.id).limit(1)) is not None:
            return locale
    return None


def read_locale(raw: str) -> str:
    """Return the typed language, the default one for nothing, or ``""`` for no language."""
    named = normalize_locale(raw, default=services_of(Settings).default_locale)
    return named if is_valid_locale(named) else ""


async def used_locales(session: Any) -> list[str]:  # noqa: ANN401 - SQLAlchemy AsyncSession
    """Return the default language and those that entries are written in."""
    stored = await session.scalars(sa.select(ContentEntry.locale).distinct())
    return sorted({services_of(Settings).default_locale, *stored})


async def translations_of(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    entry: ContentEntry,
) -> list[ContentEntry]:
    """Return the entry in its other languages: same collection, same address."""
    stmt = sa.select(ContentEntry).where(
        ContentEntry.collection_slug == entry.collection_slug,
        ContentEntry.slug == entry.slug,
        ContentEntry.id != entry.id,
    )
    return list(await session.scalars(stmt.order_by(ContentEntry.locale)))


@contextmanager
def in_content_language(locale: str) -> Generator[None]:
    """Write in the language of an entry, or in the content's own when the app lacks it."""
    with in_language(services_of(Settings).default_locale), use_locale(locale):
        yield
