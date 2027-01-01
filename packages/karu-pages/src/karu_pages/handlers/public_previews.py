"""Public signed draft preview handler (protected by ``ValidateSignature`` middleware)."""

from __future__ import annotations

from karu import db
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response

from karu_pages.models import Page
from karu_pages.renderer import render_page_response
from karu_pages.urls import preview_mark


async def show(request: Request) -> Response:
    """Render a draft or staged page for stakeholders holding a valid signed preview link."""
    try:
        page_id = request.path_int("page")
    except ValueError as exc:
        raise NotFoundError("Page was not found.") from exc
    if page_id < 1 or page_id > (1 << 63) - 1:
        raise NotFoundError("Page was not found.")

    async with db.session(read_only=True) as session:
        page = await session.get(Page, page_id)
    if page is None or request.query_params.get("made") != preview_mark(page):
        raise NotFoundError("Page was not found.")

    resp = await render_page_response(
        page,
        preview=True,
        request=request,
        preview_label=_("Shared draft preview"),
    )
    resp.headers["Cache-Control"] = "private, no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp
