"""Exporting pages as portable JSON bundles: ``index`` exports all, ``show`` exports one."""

from __future__ import annotations

from karu.db import NotFoundError
from karu.storage import safe_content_disposition
from karu.web import Request, Response

from karu_pages.blocks import normalize_slug
from karu_pages.sync import dumps_bundle, export_bundle
from karu_pages.urls import parse_positive_int64


async def index(request: Request) -> Response:
    """Download all pages (or only published pages) as a portable JSON bundle."""
    published_only = request.query_params.get("published_only", "").lower() in ("1", "true", "yes")
    slug_param = request.query_params.get("slug", "").strip()
    slugs = [s.strip() for s in slug_param.split(",") if s.strip()] if slug_param else None
    bundle = await export_bundle(slugs=slugs, published_only=published_only)
    filename = "karu-pages-published.json" if published_only else "karu-pages-export.json"
    return _json_download(bundle, filename)


async def show(request: Request) -> Response:
    """Download a single page as a portable JSON bundle."""
    page_id = parse_positive_int64(request, "page", "Page was not found.")
    bundle = await export_bundle(page_id=page_id)
    if not bundle["pages"]:
        raise NotFoundError("Page was not found.")
    safe_slug = (normalize_slug(str(bundle["pages"][0]["slug"])) or "page").replace("/", "-")
    return _json_download(bundle, f"page-{safe_slug}.json")


def _json_download(bundle: dict[str, object], filename: str) -> Response:
    return Response(
        status=200,
        body=dumps_bundle(bundle).encode("utf-8"),
        media_type="application/json; charset=utf-8",
    ).with_header("Content-Disposition", safe_content_disposition(filename))
