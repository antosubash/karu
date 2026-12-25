"""Public route handler serving uploaded page builder media assets."""

from __future__ import annotations

from karu.web import Request, Response

from karu_pages.handlers.media import _serve_media


async def show(request: Request) -> Response:
    """Serve an uploaded image asset publicly with immutable caching."""
    return await _serve_media(request, public=True)
