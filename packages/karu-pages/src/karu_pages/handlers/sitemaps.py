"""XML sitemap of the published, indexable pages and of what other packages add."""

from __future__ import annotations

from datetime import UTC, datetime
from xml.sax.saxutils import escape as xml_escape

import sqlalchemy as sa
from karu import db, services_of
from karu.web import Request, Response

from karu_pages.caching import current_generation, get_cached_sitemap, put_cached_sitemap
from karu_pages.models import Page
from karu_pages.settings import Settings
from karu_pages.urls import on_app_url, page_url_path


async def show(request: Request) -> Response:
    """Return an XML sitemap of every published page with ``noindex=False``, and more."""
    entries = [await _page_entries()]
    for source in services_of(Settings).builder.sitemap_sources:
        entries.extend(_url(entry.path, entry.updated_at) for entry in await source())

    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(entries)
        + "</urlset>\n"
    )
    resp = Response(
        body=body.encode("utf-8"),
        status=200,
        media_type="application/xml; charset=utf-8",
    )
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


async def _page_entries() -> str:
    """Return the pages' part, which is cached until a page changes."""
    cached = await get_cached_sitemap()
    if cached is not None:
        return cached

    generation = await current_generation()
    stmt = (
        sa.select(Page.slug, Page.locale, Page.is_homepage, Page.updated_at)
        .where(Page.status == "published", Page.noindex.is_(False))
        .order_by(Page.updated_at.desc(), Page.id.asc())
    )
    async with db.session(read_only=True) as session:
        rows = (await session.execute(stmt)).all()

    entries = "".join(
        _url(page_url_path(slug, locale=locale, is_homepage=bool(is_homepage)), updated_at)
        for slug, locale, is_homepage, updated_at in rows
    )
    await put_cached_sitemap(entries, generation=generation)
    return entries


def _url(path: str | None, updated_at: datetime | None) -> str:
    address = on_app_url(path)
    if not address:
        return ""
    lastmod = ""
    if updated_at is not None:
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        lastmod = f"<lastmod>{updated_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}</lastmod>"
    return f"  <url><loc>{xml_escape(address)}</loc>{lastmod}</url>\n"
