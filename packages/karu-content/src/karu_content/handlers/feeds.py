"""RSS 2.0 and Atom 1.0 feed handlers for ``karu-content`` collections."""

from __future__ import annotations

from urllib.parse import urlencode

from karu import dates, db, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response
from sqlalchemy.orm import defer

from karu_content.caching import (
    apply_public_cache_headers,
    cached_or_not_modified,
    compute_etag,
    current_generation,
    matches_etag,
    not_modified_response,
    put_cached_payload,
)
from karu_content.feeds import render_atom, render_rss
from karu_content.languages import asked_locale, in_content_language, listing_locale
from karu_content.models import ContentEntry
from karu_content.settings import Settings
from karu_content.urls import absolute_url, entry_absolute_url


async def _recent_entries(
    collection_slug: str, limit: int, asked: str
) -> list[tuple[ContentEntry, str]]:
    async with db.session(read_only=True) as session:
        default = services_of(Settings).default_locale
        language = asked or await listing_locale(session, collection_slug, default)
        entries = list(
            (
                await session.scalars(
                    ContentEntry.published(collection_slug=collection_slug, locale=language)
                    .options(defer(ContentEntry.blocks), defer(ContentEntry.fields))
                    .order_by(ContentEntry.published_at.desc(), ContentEntry.id.desc())
                    .limit(limit)
                )
            ).all()
        )
    return [(entry, entry_absolute_url(entry) or "") for entry in entries]


def _feed_url(collection_slug: str, kind: str, asked: str) -> str:
    url = absolute_url(f"public.{collection_slug}.{kind}")
    return f"{url}?{urlencode({'locale': asked})}" if asked else url


async def index(request: Request, *, collection_slug: str) -> Response:
    """Serve the RSS 2.0 XML feed for ``collection_slug``."""
    settings = services_of(Settings)
    collection = settings.collection(collection_slug)
    if collection is None or not collection.feeds:
        raise NotFoundError(_("Feed not found."))

    asked = asked_locale(request)
    cache_key = f"feed:{collection.slug}:rss:{asked}"
    cached = await cached_or_not_modified(request, cache_key)
    if cached is not None:
        return cached

    generation = await current_generation()
    site_name = settings.site_name(request.app)
    entries = await _recent_entries(collection.slug, settings.feed_limit, asked)
    # A feed is in one language, whatever the reader's: it is kept and shared.
    with in_content_language(asked or settings.default_locale):
        xml = render_rss(
            site_name=site_name,
            collection=collection,
            site_url=absolute_url(f"public.{collection.slug}.index"),
            feed_url=_feed_url(collection.slug, "rss", asked),
            entries=entries,
        )
    content_type = "application/rss+xml; charset=utf-8"
    etag = compute_etag(xml)
    if entries or not asked:  # keep no copy of the empty feeds of made-up languages
        await put_cached_payload(
            cache_key,
            {"body": xml, "etag": etag, "content_type": content_type},
            generation=generation,
        )
    if matches_etag(request, etag):
        return not_modified_response(etag=etag, cache_ttl=settings.cache_ttl)
    resp = Response(body=xml.encode("utf-8"), status=200).with_header("content-type", content_type)
    return apply_public_cache_headers(resp, etag=etag, cache_ttl=settings.cache_ttl)


async def show(request: Request, *, collection_slug: str) -> Response:
    """Serve the Atom 1.0 XML feed for ``collection_slug``."""
    settings = services_of(Settings)
    collection = settings.collection(collection_slug)
    if collection is None or not collection.feeds:
        raise NotFoundError(_("Feed not found."))

    asked = asked_locale(request)
    cache_key = f"feed:{collection.slug}:atom:{asked}"
    cached = await cached_or_not_modified(request, cache_key)
    if cached is not None:
        return cached

    generation = await current_generation()
    site_name = settings.site_name(request.app)
    entries = await _recent_entries(collection.slug, settings.feed_limit, asked)
    # A feed is in one language, whatever the reader's: it is kept and shared.
    with in_content_language(asked or settings.default_locale):
        xml = render_atom(
            site_name=site_name,
            collection=collection,
            site_url=absolute_url(f"public.{collection.slug}.index"),
            feed_url=_feed_url(collection.slug, "atom", asked),
            entries=entries,
            now=dates.now(),
        )
    content_type = "application/atom+xml; charset=utf-8"
    etag = compute_etag(xml)
    if entries or not asked:  # keep no copy of the empty feeds of made-up languages
        await put_cached_payload(
            cache_key,
            {"body": xml, "etag": etag, "content_type": content_type},
            generation=generation,
        )
    if matches_etag(request, etag):
        return not_modified_response(etag=etag, cache_ttl=settings.cache_ttl)
    resp = Response(body=xml.encode("utf-8"), status=200).with_header("content-type", content_type)
    return apply_public_cache_headers(resp, etag=etag, cache_ttl=settings.cache_ttl)
