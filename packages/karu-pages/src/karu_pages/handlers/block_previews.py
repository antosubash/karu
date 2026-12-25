"""Live single-block preview rendering (``store``) for fast inspector updates."""

from __future__ import annotations

from collections.abc import Mapping

from karu import services_of
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response
from markupsafe import Markup

from karu_pages.blocks import BlockValidationError, payload_locale, validate_block
from karu_pages.renderer import render_single_block
from karu_pages.settings import Settings


async def store(request: Request) -> Response:
    """Render a single block (with its slots) into editor-mode HTML."""
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, Mapping) or "block" not in payload:
        return json_response(
            {"error": _("Expected a JSON object with a 'block' object.")}, status=422
        )
    settings = services_of(Settings)
    issues: list[BlockValidationError] = []
    try:
        validated = validate_block(payload["block"], settings.registry, issues=issues)
    except BlockValidationError as exc:
        return json_response({"error": str(exc), "field": exc.field}, status=422)
    html: Markup = await render_single_block(
        validated,
        editing=True,
        registry=settings.registry,
        locale=payload_locale(payload),
    )
    return json_response(
        {"block": validated, "html": str(html), "errors": [issue.payload() for issue in issues]}
    )
