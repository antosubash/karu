"""Public route handler serving published pages."""

from __future__ import annotations

from karu.web import Request, Response

from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.renderer import render_page


async def show(request: Request) -> Response:
    """Render a published page by its URL slug, or respond 404/redirect for drafts/renamed slugs."""
    slug = request.path_value("slug")
    raw_locale = request.query_params.get("locale", "").strip()
    explicit_locale: str | None = None
    if raw_locale:
        cand = normalize_locale(raw_locale, default="")
        if is_valid_locale(cand):
            explicit_locale = cand
    return await render_page(slug, request=request, locale=explicit_locale)
