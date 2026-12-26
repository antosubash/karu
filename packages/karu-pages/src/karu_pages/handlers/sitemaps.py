"""XML sitemap handler listing all published, indexable pages."""

from __future__ import annotations

from urllib.parse import urlencode
from xml.sax.saxutils import escape as xml_escape

import sqlalchemy as sa
from karu import db, services_of
from karu.web import Request, Response

from karu_pages.caching import get_cached_sitemap, put_cached_sitemap
from karu_pages.models import Page
from karu_pages.settings import Settings
from karu_pages.urls import public_address


async def show(request: Request) -> Response:
    """Return an XML sitemap of every published page with ``noindex=False``."""
    origin = request.root.rstrip("/")
    cached = await get_cached_sitemap(origin)
    if cached is not None:
        resp = Response(
            body=cached.encode("utf-8"),
            status=200,
            media_type="application/xml; charset=utf-8",
        )
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp

    settings = services_of(Settings)
    stmt = (
        sa.select(Page.slug, Page.locale, Page.is_homepage, Page.updated_at)
        .where(Page.status == "published", Page.noindex.is_(False))
        .order_by(Page.updated_at.desc(), Page.id.asc())
    )
    async with db.session(read_only=True) as session:
        rows = (await session.execute(stmt)).all()

    entries: list[str] = []
    for slug, locale, is_homepage, updated_at in rows:
        if is_homepage and settings.mount_homepage:
            path = (
                f"/?{urlencode({'locale': locale})}"
                if locale and locale != settings.default_locale
                else "/"
            )
        else:
            path = public_address(slug, locale=locale) or ""
        if not path:
            continue
        loc = xml_escape(f"{origin}{path}")
        lastmod = ""
        if updated_at is not None:
            lastmod = f"<lastmod>{updated_at.strftime('%Y-%m-%dT%H:%M:%SZ')}</lastmod>"
        entries.append(f"  <url><loc>{loc}</loc>{lastmod}</url>")

    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(entries)
        + ("\n" if entries else "")
        + "</urlset>\n"
    )
    await put_cached_sitemap(origin, body)
    resp = Response(
        body=body.encode("utf-8"),
        status=200,
        media_type="application/xml; charset=utf-8",
    )
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp
