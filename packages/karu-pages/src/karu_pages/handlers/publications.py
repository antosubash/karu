"""Publishing and unpublishing a page: ``store`` publishes, ``destroy`` returns to draft."""

from __future__ import annotations

import copy
from typing import Any

from karu import dates, db, services_of
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_pages.caching import forget_page_cache
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import PagePublished, PageUnpublished, emit
from karu_pages.models import Page
from karu_pages.scheduling import format_instant
from karu_pages.settings import Settings
from karu_pages.snapshots import record_snapshot
from karu_pages.urls import address, page_public_url, parse_positive_int64


async def store(request: Request) -> Response:
    """Publish a page (or promote staged draft edits to live) so visitors see the latest version."""
    page_id = parse_positive_int64(request, "page", "Page was not found.")
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    settings = services_of(Settings)
    async with db.session() as session:
        page = await session.get(Page, page_id)
        if page is None:
            raise NotFoundError("Page was not found.")
        if page.status != "published" or page.has_unpublished_changes:
            await record_snapshot(
                session,
                page,
                reason="before_publish",
                author_id=actor_id,
                max_snapshots=settings.max_snapshots_per_page,
            )
        page.status = "published"
        page.published_at = dates.now()
        page.published_title = page.title
        page.published_description = page.description
        page.published_og_image = page.og_image
        page.published_blocks = copy.deepcopy(page.blocks or [])
        page.publish_at = None
        page.version = (page.version or 1) + 1
        await session.flush()

    await forget_page_cache(page.slug, page.locale)
    await bump_chrome_cache_generation()
    await emit(PagePublished(page.id, page.slug, page.locale, actor_id=actor_id))

    if request.expects_json():
        return json_response(_status_payload(page))
    request.session.flash("pages_status", _("Page published."))
    return redirect(address("edit", page.id), status=303)


async def destroy(request: Request) -> Response:
    """Revert a published page back to draft."""
    page_id = parse_positive_int64(request, "page", "Page was not found.")
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    settings = services_of(Settings)
    async with db.session() as session:
        page = await session.get(Page, page_id)
        if page is None:
            raise NotFoundError("Page was not found.")
        if page.status != "draft":
            await record_snapshot(
                session,
                page,
                reason="before_unpublish",
                author_id=actor_id,
                max_snapshots=settings.max_snapshots_per_page,
            )
        page.status = "draft"
        page.published_title = None
        page.published_description = None
        page.published_og_image = None
        page.published_blocks = None
        page.unpublish_at = None
        page.version = (page.version or 1) + 1
        await session.flush()

    await forget_page_cache(page.slug, page.locale)
    await bump_chrome_cache_generation()
    await emit(PageUnpublished(page.id, page.slug, page.locale, actor_id=actor_id))

    if request.expects_json():
        return json_response(_status_payload(page))
    request.session.flash("pages_status", _("Page moved back to draft."))
    return redirect(address("edit", page.id), status=303)


def _status_payload(page: Page) -> dict[str, Any]:
    return {
        "id": page.id,
        "status": page.status,
        "is_published": page.is_published,
        "has_unpublished_changes": page.has_unpublished_changes,
        "publish_at": format_instant(page.publish_at),
        "unpublish_at": format_instant(page.unpublish_at),
        "version": page.version,
        "published_at": page.published_at.isoformat() if page.published_at else None,
        "public_url": page_public_url(page) if page.is_published else None,
    }
