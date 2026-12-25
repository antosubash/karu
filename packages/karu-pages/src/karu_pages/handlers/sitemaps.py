"""XML sitemap handler listing all published, indexable pages."""

from __future__ import annotations

from xml.sax.saxutils import escape as xml_escape

import sqlalchemy as sa
from karu import db
from karu.web import Request, Response

from karu_pages.models import Page
from karu_pages.urls import page_public_url


async def show(request: Request) -> Response:
    """Return an XML sitemap of every published page with ``noindex=False``."""
    origin = request.root.rstrip("/")
    stmt = (
        sa.select(Page)
        .where(Page.status == "published", Page.noindex.is_(False))
        .order_by(Page.updated_at.desc(), Page.id.asc())
    )
    async with db.session(read_only=True) as session:
        pages = list((await session.scalars(stmt)).all())

    entries: list[str] = []
    for page in pages:
        path = page_public_url(page) or ""
        if not path:
            continue
        loc = xml_escape(f"{origin}{path}")
        lastmod = ""
        if page.updated_at is not None:
            lastmod = f"<lastmod>{page.updated_at.strftime('%Y-%m-%dT%H:%M:%SZ')}</lastmod>"
        entries.append(f"  <url><loc>{loc}</loc>{lastmod}</url>")

    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(entries)
        + ("\n" if entries else "")
        + "</urlset>\n"
    )
    resp = Response(
        body=body.encode("utf-8"),
        status=200,
        media_type="application/xml; charset=utf-8",
    )
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp
