"""Optional root homepage route handler when ``mount_homepage=True``."""

from __future__ import annotations

from urllib.parse import urlencode

from karu import services_of
from karu.db import NotFoundError
from karu.web import Request, Response, redirect

from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.renderer import render_homepage
from karu_pages.settings import Settings


async def show(request: Request) -> Response:
    """Render the published page flagged ``is_homepage=True`` at ``/``."""
    raw_locale = request.query_params.get("locale", "").strip()
    explicit_locale: str | None = None
    if raw_locale:
        cand = normalize_locale(raw_locale, default="")
        if is_valid_locale(cand):
            explicit_locale = cand
    try:
        return await render_homepage(request=request, locale=explicit_locale)
    except NotFoundError:
        default = services_of(Settings).default_locale
        if explicit_locale is None or explicit_locale == default:
            raise
        # A menu on a page in that language leads here: send it to the homepage there is.
        rest = [(k, v) for k, v in request.query_params.multi_items() if k != "locale"]
        return redirect(f"/?{urlencode([('locale', default), *rest])}")
