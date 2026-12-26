"""Generate temporary signed preview links for sharing drafts without builder login."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from karu import db, require_app, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response

from karu_pages.models import Page
from karu_pages.settings import Settings
from karu_pages.urls import preview_mark

_MAX_HOURS = 24 * 30


async def store(request: Request) -> Response:
    """Issue a signed, expiring preview URL for a page."""
    try:
        page_id = request.path_int("page")
    except ValueError as exc:
        raise NotFoundError("Page was not found.") from exc
    if page_id < 1 or page_id > (1 << 63) - 1:
        raise NotFoundError("Page was not found.")

    if services_of(Settings).public_path is None:
        return json_response(
            {"error": _("Shareable preview links require public_path to be enabled.")},
            status=422,
        )

    async with db.session(read_only=True) as session:
        page = await session.get(Page, page_id)
    if page is None:
        raise NotFoundError("Page was not found.")

    hours = 48
    try:
        body: Any = await request.json()
    except Exception:
        body = {}
    if isinstance(body, Mapping) and "hours" in body:
        raw_hours = body["hours"]
        if isinstance(raw_hours, (int, float)) and not isinstance(raw_hours, bool):
            hours = max(1, min(int(raw_hours), _MAX_HOURS))

    app = require_app("karu_pages")
    signed_url = app.urls.temporary_signed_route(
        "pages.public.preview.show",
        timedelta(hours=hours),
        page.id,
        made=preview_mark(page),
    )
    return json_response({"url": signed_url, "expires_in_hours": hours}, status=201)
