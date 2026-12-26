"""Read and check what the studio's entry form sends."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from karu.dates import app_timezone, from_wall_time
from karu.i18n import gettext as _

from karu_content.collections import Collection, cover_image_url
from karu_content.models import ContentEntry
from karu_content.sync_markdown import unusable_tags
from karu_content.urls import clean_slug

__all__ = [
    "check_locale",
    "check_tags",
    "new_draft_key",
    "read_cover_image",
    "read_publish_at",
    "source_of_translation",
    "taken_slug",
    "typed_slug",
]


def read_publish_at(raw: str, errors: dict[str, str]) -> datetime | None:
    """Read the schedule field. A time without a zone is in ``APP_TIMEZONE``."""
    text = raw.strip()
    if not text:
        return None
    try:
        return from_wall_time(datetime.fromisoformat(text)).astimezone(UTC)
    except (ValueError, OverflowError):  # unreadable, or a time the clocks skip
        errors["publish_at"] = _("“{value}” is not a date and time in {zone}.").format(
            value=text[:40], zone=app_timezone()
        )
        return None


def read_cover_image(raw: str, errors: dict[str, str]) -> str:
    cleaned = cover_image_url(raw)
    if raw and not cleaned:
        errors["cover_image"] = _(
            "Enter an address that starts with https://, http:// or /, at most 500 characters."
        )
    return cleaned


def check_tags(names: list[str], errors: dict[str, str]) -> None:
    if unusable := unusable_tags(names):
        errors["tags"] = _("A tag needs at least one letter or number: {tags}").format(
            tags=", ".join(unusable)[:80]
        )


def check_locale(locale: str, errors: dict[str, str]) -> None:
    if not locale:
        errors["locale"] = _("Enter a language code, such as en, es or pt-BR.")


def taken_slug() -> str:
    return _("An entry with this slug already exists in this collection and language.")


def new_draft_key(collection: Collection, source: ContentEntry | None) -> str:
    """Return the name the browser keeps a new entry's draft under."""
    return f"new:{collection.slug}:{source.id}" if source else f"new:{collection.slug}"


async def source_of_translation(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    raw_id: str,
) -> ContentEntry | None:
    """Return the entry that a new one translates, or ``None``."""
    if not (raw_id.isascii() and raw_id.isdigit() and len(raw_id) < 19):
        return None
    return await session.get(ContentEntry, int(raw_id))


def typed_slug(raw: str, *, keep: ContentEntry | None) -> str:
    """Return the slug for what was typed, leaving the address of ``keep`` as it is.

    A synced address can hold a ``/``, and one address is what links translations.
    """
    return keep.slug if keep is not None and raw == keep.slug else clean_slug(raw)
