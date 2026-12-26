"""Duplicating an existing page into a fresh draft copy."""

from __future__ import annotations

import secrets
from typing import Any

import sqlalchemy as sa
from karu import db, services_of
from karu.auth import user
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_pages.blocks import (
    BlockValidationError,
    filter_known_blocks,
    normalize_slug,
    validate_blocks,
)
from karu_pages.caching import bump_page_cache_generation
from karu_pages.events import PageSaved, emit
from karu_pages.models import Page
from karu_pages.redirects import clear_redirect_for_slug
from karu_pages.settings import Settings
from karu_pages.urls import address, parse_positive_int64

_MAX_SLUG_LENGTH = 160
_MAX_COPY_ATTEMPTS = 5


async def store(request: Request) -> Response:
    """Clone an existing page and its blocks as a new draft."""
    page_id = parse_positive_int64(request, "page", "Page was not found.")

    async with db.session(read_only=True) as session:
        source = await session.get(Page, page_id)
    if source is None:
        raise NotFoundError("Page was not found.")

    settings = services_of(Settings)
    known = filter_known_blocks(_strip_ids(source.blocks or []), settings.registry)
    try:
        cloned_blocks = validate_blocks(known, settings.registry)
    except BlockValidationError as exc:
        if request.expects_json():
            return json_response({"error": str(exc)}, status=422)
        request.session.flash("pages_error", str(exc))
        return redirect(address("index"), status=303)

    current = user()
    author_id = str(current.auth_id()) if current is not None else None

    copy_page: Page | None = None
    for attempt in range(_MAX_COPY_ATTEMPTS):
        try:
            async with db.session() as session:
                new_slug = await _unique_copy_slug(
                    session, source.slug, locale=source.locale, force_random=attempt > 0
                )
                copy_page = Page(
                    title=f"{source.title} (Copy)"[:255],
                    slug=new_slug,
                    locale=source.locale,
                    description=source.description,
                    og_image=source.og_image,
                    noindex=source.noindex,
                    header_slug=source.header_slug,
                    footer_slug=source.footer_slug,
                    status="draft",
                    blocks=cloned_blocks,
                    author_id=author_id,
                )
                session.add(copy_page)
                await session.flush()
                await clear_redirect_for_slug(session, locale=source.locale, slug=new_slug)
            break
        except UniqueViolationError:
            copy_page = None
            continue

    if copy_page is None:
        msg = _("Could not generate a unique slug for the duplicated page. Please try again.")
        if request.expects_json():
            return json_response({"error": msg}, status=409)
        request.session.flash("pages_error", msg)
        return redirect(address("index"), status=303)

    await bump_page_cache_generation()  # its slug may have been a redirect until now
    await emit(
        PageSaved(
            page_id=copy_page.id,
            slug=copy_page.slug,
            locale=copy_page.locale,
            status=copy_page.status,
            version=copy_page.version,
            actor_id=author_id,
        )
    )
    request.session.flash("pages_status", _("Page duplicated as a draft."))
    return redirect(address("edit", copy_page.id), status=303)


def _strip_ids(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stripped: list[dict[str, Any]] = []
    for block in blocks:
        slots = block.get("slots") or {}
        stripped.append(
            {
                "type": block.get("type"),
                "props": dict(block.get("props") or {}),
                "slots": {name: _strip_ids(children) for name, children in slots.items()},
            }
        )
    return stripped


def _slug_with_suffix(base_slug: str, suffix: str) -> str:
    clean_suffix = suffix.lstrip("-")
    max_base = max(1, _MAX_SLUG_LENGTH - len(clean_suffix) - 1)
    trimmed_base = normalize_slug(base_slug)[:max_base].rstrip("-") or "page"
    return normalize_slug(f"{trimmed_base}-{clean_suffix}")


async def _unique_copy_slug(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    base_slug: str,
    *,
    locale: str = "en",
    force_random: bool = False,
) -> str:
    if force_random:
        return _slug_with_suffix(base_slug, f"copy-{secrets.token_hex(4)}")

    prefix = normalize_slug(base_slug)[: _MAX_SLUG_LENGTH - 12].rstrip("-/") or "page"
    existing = set(
        (
            await session.scalars(
                sa.select(Page.slug).where(Page.locale == locale, Page.slug.like(f"{prefix}%"))
            )
        ).all()
    )
    candidate = _slug_with_suffix(base_slug, "copy")
    if candidate not in existing:
        return candidate
    for index in range(2, 1000):
        candidate = _slug_with_suffix(base_slug, f"copy-{index}")
        if candidate not in existing:
            return candidate
    return _slug_with_suffix(base_slug, f"copy-{secrets.token_hex(4)}")
