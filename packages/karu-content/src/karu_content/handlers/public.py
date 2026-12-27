"""Public reader handlers for collection listings and entry detail pages."""

from __future__ import annotations

import math
from collections.abc import Sequence, Set
from email.utils import format_datetime
from typing import Any
from urllib.parse import urlencode

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response
from karu_pages import render_blocks
from karu_pages.renderer import recording_types
from karu_pages.settings import Settings as PagesSettings

from karu_content.caching import (
    apply_public_cache_headers,
    cached_or_not_modified,
    compute_etag,
    current_generation,
    matches_etag,
    not_modified_response,
    put_cached_payload,
)
from karu_content.collections import Collection
from karu_content.languages import asked_locale, in_content_language, listing_locale
from karu_content.markdown import render_markdown
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets, forms_of, site_chrome
from karu_content.urls import (
    address,
    collection_index_url,
    entry_absolute_url,
    entry_public_url,
    lookup_slug,
)

_MAX_SEARCH_LEN = 200


def _collection_from_route(request: Request, collection_slug: str) -> Collection:
    settings = services_of(Settings)
    col = settings.collection(collection_slug)
    if col is None:
        raise NotFoundError(_("Collection not found."))
    return col


def _public_chrome(request: Request, collection: Collection, locale: str = "") -> dict[str, Any]:
    """Return what every public page shows. ``locale`` is the language its feeds are in."""
    settings = services_of(Settings)
    return {
        "brand": services_of(Settings).brand_of(request.app),
        "collections": settings.collections,
        "collection": collection,
        "enable_newsletter": settings.enable_newsletter,
        "newsletter_action": (
            address("public.newsletter.subscribe") if settings.enable_newsletter else None
        ),
        "rss_url": _feed_address(collection, "rss", locale),
        "atom_url": _feed_address(collection, "atom", locale),
        "collection_url": collection_index_url(collection),
    }


def _feed_address(collection: Collection, kind: str, locale: str) -> str | None:
    if not collection.feeds:
        return None
    path = address(f"public.{collection.slug}.{kind}")
    if locale and locale != services_of(Settings).default_locale:
        return f"{path}?{urlencode({'locale': locale})}"
    return path


async def index(request: Request, *, collection_slug: str, fresh: bool = False) -> Response:
    """Render a paginated public collection index with optional tag and search filters."""
    settings = services_of(Settings)
    collection = _collection_from_route(request, collection_slug)
    tag_slug = lookup_slug(request.query_params.get("tag", ""))
    # No database column holds a NUL, and SQLite refuses very long patterns.
    q = request.query_params.get("q", "").replace("\x00", "").strip()[:_MAX_SEARCH_LEN]
    try:
        page = max(1, int(request.query_params.get("page", "1") or "1"))
    except ValueError:
        page = 1
    requested_page = page

    ui_locale = (current_locale() or settings.default_locale).strip().lower()
    # ``fresh`` is a page shown again with what a visitor typed, which is theirs alone.
    asked = asked_locale(request)
    cache_key = None if q or fresh else f"index:{collection.slug}:{ui_locale}:{tag_slug}:{page}"
    if cache_key is not None and asked:
        cache_key = f"{cache_key}:{asked}"
    if cache_key is not None:
        cached = await cached_or_not_modified(request, cache_key)
        if cached is not None:
            return cached

    generation = await current_generation()
    per_page = collection.per_page or settings.per_page
    stmt = ContentEntry.published(collection_slug=collection.slug)
    active_tag: ContentTag | None = None

    async with db.session(read_only=True) as session:
        language = asked or await listing_locale(session, collection.slug, ui_locale)
        if language is not None:
            stmt = stmt.where(ContentEntry.locale == language)
        if tag_slug:
            active_tag = (
                await session.scalars(sa.select(ContentTag).where(ContentTag.slug == tag_slug))
            ).first()
            if active_tag is None:
                raise NotFoundError(_("Tag not found."))
            stmt = stmt.join(ContentEntryTag, ContentEntryTag.entry_id == ContentEntry.id).where(
                ContentEntryTag.tag_id == active_tag.id
            )
        if q:
            stmt = stmt.where(
                sa.or_(
                    ContentEntry.title.icontains(q, autoescape=True),
                    ContentEntry.summary.icontains(q, autoescape=True),
                    ContentEntry.body_markdown.icontains(q, autoescape=True),
                )
            )

        total = int(
            (await session.scalar(sa.select(sa.func.count()).select_from(stmt.subquery()))) or 0
        )
        total_pages = max(1, math.ceil(total / per_page))
        page = min(page, total_pages)
        from sqlalchemy.orm import defer

        entries = list(
            (
                await session.scalars(
                    stmt.options(
                        defer(ContentEntry.body_markdown),
                        defer(ContentEntry.blocks),
                    )
                    .order_by(ContentEntry.published_at.desc(), ContentEntry.id.desc())
                    .offset((page - 1) * per_page)
                    .limit(per_page)
                )
            ).all()
        )
        tags = list(
            (
                await session.scalars(
                    sa.select(ContentTag)
                    .join(ContentEntryTag, ContentEntryTag.tag_id == ContentTag.id)
                    .join(ContentEntry, ContentEntry.id == ContentEntryTag.entry_id)
                    .where(
                        ContentEntry.collection_slug == collection.slug,
                        ContentEntry.status == "published",
                        sa.true() if language is None else ContentEntry.locale == language,
                    )
                    .distinct()
                    .order_by(ContentTag.name)
                )
            ).all()
        )
        entry_ids = [e.id for e in entries]
        entry_tags_map: dict[int, list[ContentTag]] = {eid: [] for eid in entry_ids}
        if entry_ids:
            pairs = (
                await session.execute(
                    sa.select(ContentEntryTag.entry_id, ContentTag)
                    .join(ContentTag, ContentTag.id == ContentEntryTag.tag_id)
                    .where(ContentEntryTag.entry_id.in_(entry_ids))
                    .order_by(ContentTag.name)
                )
            ).all()
            for eid, tag_obj in pairs:
                entry_tags_map[eid].append(tag_obj)

    items = [
        {
            "entry": entry,
            "url": entry_public_url(entry, collection),
            "tags": entry_tags_map.get(entry.id, []),
            "card_fields": _visible_fields(collection, entry.fields or {}, card_only=True),
        }
        for entry in entries
    ]
    chrome, types = await site_chrome(
        request, locale=ui_locale, form_action=forms_of(collection, lang=ui_locale, locale=asked)
    )
    cacheable = _cacheable(types)
    resp = view(
        "content::public/index",
        {
            **_public_chrome(request, collection, language or ""),
            "asked_locale": asked,
            "list_locale": asked,
            **chrome,
            **builder_assets(types),
            "items": items,
            "tags": tags,
            "active_tag": active_tag,
            "q": q,
            "page": page,
            "total_pages": total_pages,
            "total": total,
        },
    )
    if cache_key is not None:
        html = resp.body.decode("utf-8")
        etag = compute_etag(html)
        ttl = settings.cache_ttl if cacheable else 0
        # No copy of a page past the last one, which shows that one, or of the empty list of a
        # made-up language: any can be asked for.
        if cacheable and page == requested_page and (total or not asked):
            await put_cached_payload(
                cache_key,
                {"body": html, "etag": etag, "content_type": "text/html; charset=utf-8"},
                generation=generation,
            )
        if matches_etag(request, etag):
            return not_modified_response(etag=etag, cache_ttl=ttl)
        return apply_public_cache_headers(resp, etag=etag, cache_ttl=ttl)
    return resp


async def show(request: Request, *, collection_slug: str) -> Response:
    """Render a published entry (Page Builder blocks or Markdown) with custom fields and tags."""
    settings = services_of(Settings)
    collection = _collection_from_route(request, collection_slug)
    slug = lookup_slug(request.path_value("slug"))
    requested_locale = request.query_params.get("locale", "").strip().lower()
    target_locale = requested_locale or settings.default_locale
    cache_key = f"entry:{collection.slug}:{target_locale}:{slug}"
    cached = await cached_or_not_modified(request, cache_key)
    if cached is not None:
        return cached

    generation = await current_generation()
    async with db.session(read_only=True) as session:
        entry = (
            await session.scalars(
                ContentEntry.published(collection_slug=collection.slug, locale=target_locale).where(
                    ContentEntry.slug == slug
                )
            )
        ).first()
        if entry is None and not requested_locale:
            entry = (
                await session.scalars(
                    ContentEntry.published(collection_slug=collection.slug)
                    .where(ContentEntry.slug == slug)
                    .order_by(ContentEntry.locale)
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

    resp, types = await _render_entry_response(request, collection, entry, tags)
    cacheable = _cacheable(types)
    html = resp.body.decode("utf-8")
    etag = compute_etag(html)
    last_modified = (
        format_datetime(entry.updated_at, usegmt=True) if entry.updated_at is not None else None
    )
    if cacheable:
        await put_cached_payload(
            cache_key,
            {
                "body": html,
                "etag": etag,
                "last_modified": last_modified,
                "content_type": "text/html; charset=utf-8",
            },
            generation=generation,
        )
    if matches_etag(request, etag):
        return not_modified_response(
            etag=etag,
            cache_ttl=settings.cache_ttl if cacheable else 0,
            last_modified=last_modified,
        )
    return apply_public_cache_headers(
        resp,
        etag=etag,
        cache_ttl=settings.cache_ttl if cacheable else 0,
        last_modified=last_modified,
    )


def _cacheable(types: Set[str]) -> bool:
    registry = services_of(PagesSettings).registry
    return all(registry.cacheable(name) for name in types)


async def _render_entry_response(
    request: Request,
    collection: Collection,
    entry: ContentEntry,
    tags: Sequence[ContentTag],
) -> tuple[Response, set[str]]:
    """Render a public ``ContentEntry`` view with ``form_action`` wired for embedded forms.

    The whole page is in the language of the entry, as a builder page is in its own. Also returns
    the types of the builder blocks on it, the site header and footer included.
    """
    async with db.session(read_only=True) as session:
        translations = list(
            await session.scalars(
                ContentEntry.published(collection_slug=collection.slug)
                .where(ContentEntry.slug == entry.slug)
                .with_only_columns(ContentEntry.locale)
                .order_by(ContentEntry.locale)
            )
        )
    alternates = [
        (locale, entry_absolute_url(entry, collection, locale=locale))
        for locale in translations
        if len(translations) > 1
    ]

    with in_content_language(entry.locale):
        form_action = forms_of(collection, entry.slug, locale=entry.locale)
        types: set[str] = set()
        if entry.is_visual:
            pages_settings = services_of(PagesSettings)
            with recording_types() as types:
                body_html = await render_blocks(
                    entry.blocks or [],
                    editing=False,
                    registry=pages_settings.registry,
                    locale=entry.locale,
                    form_action=form_action,
                )
        else:
            body_html = render_markdown(entry.body_markdown)

        chrome, chrome_types = await site_chrome(
            request, locale=entry.locale, form_action=form_action
        )
        types = types | chrome_types
        assets = builder_assets(types)
        response = view(
            "content::public/show",
            {
                **_public_chrome(request, collection, entry.locale),
                "alternates": alternates,
                # The lists this page links show its language, so that they have this entry.
                "list_locale": entry.locale,
                **chrome,
                **assets,
                "builder_styles": assets["builder_styles"] or entry.is_visual,
                "entry": entry,
                "page_locale": entry.locale,
                "tags": tags,
                "body_html": body_html,
                "custom_fields": _visible_fields(collection, entry.fields or {}, card_only=False),
                "canonical_url": entry_absolute_url(entry, collection),
            },
        )
    return response, types


def _visible_fields(
    collection: Collection,
    values: dict[str, Any],
    *,
    card_only: bool,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for spec in collection.fields:
        if card_only and not spec.show_in_card:
            continue
        val = values.get(spec.name)
        if val in (None, "", False):
            continue
        display = val
        if spec.kind == "select":
            option_map = dict(spec.options)
            chosen = option_map.get(str(val))
            display = _(chosen) if chosen else val
        elif spec.kind == "checkbox":
            display = _("Yes")
        rows.append(
            {
                "name": spec.name,
                "label": _(spec.label),
                "kind": spec.kind,
                "value": val,
                "display": display,
            }
        )
    return rows
