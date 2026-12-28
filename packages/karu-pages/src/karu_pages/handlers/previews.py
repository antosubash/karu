"""Authenticated page previews (``show``) and live canvas tree rendering (``store``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response
from markupsafe import Markup

from karu_pages.blocks import BlockValidationError, payload_locale, validate_blocks
from karu_pages.models import Page
from karu_pages.renderer import render_blocks, render_page_response
from karu_pages.settings import Settings
from karu_pages.studio import new_block_defaults
from karu_pages.urls import parse_positive_int64


async def show(request: Request) -> Response:
    """Preview any page (draft or published) inside the authenticated builder."""
    page_id = parse_positive_int64(request, "page", "Page was not found.")

    async with db.session(read_only=True) as session:
        page = await session.get(Page, page_id)
    if page is None:
        raise NotFoundError("Page was not found.")
    return await render_page_response(
        page,
        preview=True,
        preview_back_url=request.app.urls.route_path("pages.edit", page.id),
    )


async def store(request: Request) -> Response:
    """Render an entire block tree into editor-mode HTML for live canvas updates."""
    payload = await _read_json_mapping(request)
    if payload is None or "blocks" not in payload:
        return json_response(
            {"error": _("Expected a JSON object with a 'blocks' list.")}, status=422
        )
    settings = services_of(Settings)
    issues: list[BlockValidationError] = []
    try:
        validated = validate_blocks(payload["blocks"], settings.registry, issues=issues)
    except BlockValidationError as exc:
        return json_response({"error": str(exc), "field": exc.field}, status=422)
    locale = payload_locale(payload)
    html: Markup = await render_blocks(
        validated,
        editing=True,
        registry=settings.registry,
        locale=locale,
    )
    return json_response(
        {
            "blocks": validated,
            "html": str(html),
            "errors": [issue.payload() for issue in issues],
            # The editor asks again when the page's language is changed.
            "defaults": new_block_defaults(locale or settings.default_locale),
        }
    )


async def _read_json_mapping(request: Request) -> Mapping[str, Any] | None:
    try:
        data = await request.json()
    except Exception:
        return None
    return data if isinstance(data, Mapping) else None
