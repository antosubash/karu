"""Optional root homepage route handler when ``mount_homepage=True``."""

from __future__ import annotations

from karu.web import Request, Response

from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.renderer import render_homepage


async def show(request: Request) -> Response:
    """Render the published page flagged ``is_homepage=True`` at ``/``."""
    raw_locale = request.query_params.get("locale", "").strip()
    explicit_locale: str | None = None
    if raw_locale:
        cand = normalize_locale(raw_locale, default="")
        if is_valid_locale(cand):
            explicit_locale = cand
    return await render_homepage(request=request, locale=explicit_locale)
