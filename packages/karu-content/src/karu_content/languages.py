"""Which language the lists and feeds of public pages show."""

from __future__ import annotations

from typing import Any

from karu import services_of
from karu.web import Request
from karu_pages.blocks import is_valid_locale, normalize_locale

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
