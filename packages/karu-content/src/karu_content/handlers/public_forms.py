"""Public handler accepting submissions from ``form`` blocks embedded in ``ContentEntry`` items."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import quote, urlencode

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.web import ForbiddenError, Request, Response, redirect
from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.forms import (
    FormState,
    comes_from_this_site,
    find_form_block,
    showing,
    submit_form_block,
)

from karu_content.collections import Collection
from karu_content.handlers.public import _render_entry_response
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.settings import Settings
from karu_content.urls import entry_public_url, lookup_slug


async def store(request: Request, *, collection_slug: str) -> Response:
    """Validate and record a submission from a published content entry's ``form`` block."""
    if not comes_from_this_site(request):
        raise ForbiddenError(_("This form can only be sent from its own website."))

    settings = services_of(Settings)
    collection = settings.collection(collection_slug)
    if collection is None:
        raise NotFoundError(_("Collection not found."))

    slug = lookup_slug(request.path_value("slug"))
    form_id = request.path_value("form_id").strip()
    raw_locale = request.query_params.get("locale", "").strip()
    target_locale = settings.default_locale
    explicit_locale = False
    if raw_locale:
        cand = normalize_locale(raw_locale, default="")
        if is_valid_locale(cand):
            target_locale = cand
            explicit_locale = True

    async with db.session(read_only=True) as session:
        entry = (
            await session.scalars(
                ContentEntry.published(collection_slug=collection.slug, locale=target_locale).where(
                    ContentEntry.slug == slug
                )
            )
        ).first()
        if entry is None and not explicit_locale:
            entry = (
                await session.scalars(
                    ContentEntry.published(collection_slug=collection.slug).where(
                        ContentEntry.slug == slug
                    )
                )
            ).first()
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        tags = list(
            (
                await session.scalars(
                    sa.select(ContentTag)
                    .join(ContentEntryTag, ContentEntryTag.tag_id == ContentTag.id)
                    .where(ContentEntryTag.entry_id == entry.id)
                    .order_by(ContentTag.name)
                )
            ).all()
        )

    if not entry.is_visual:
        raise NotFoundError(_("Form block not found."))

    block = await find_form_block(entry.blocks or [], form_id)
    if block is None:
        raise NotFoundError(_("Form block not found."))

    async def render_again(state: FormState, status: int) -> Response:
        return await _show_again(request, collection, entry, tags, state, status=status)

    return await submit_form_block(
        request,
        block=block,
        form_id=form_id,
        source_slug=f"{entry.collection_slug}/{entry.slug}",
        page_id=None,
        render_again=render_again,
        on_sent=lambda: _sent(collection, entry, form_id),
    )


async def _show_again(
    request: Request,
    collection: Collection,
    entry: ContentEntry,
    tags: Sequence[ContentTag],
    state: FormState,
    *,
    status: int,
) -> Response:
    with showing(state):
        resp = await _render_entry_response(request, collection, entry, tags)
    return resp.with_status(status).with_header("Cache-Control", "private, no-store")


def _sent(collection: Collection, entry: ContentEntry, form_id: str) -> Response:
    url = entry_public_url(entry, collection) or "/"
    if "?" not in url and current_locale() != entry.locale:
        url = f"{url}?{urlencode({'locale': entry.locale})}"
    return redirect(f"{url}#kp-sent-{quote(form_id, safe='')}", status=303)
