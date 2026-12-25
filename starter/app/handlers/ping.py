"""A heartbeat for scripts and monitors."""

from __future__ import annotations

from karu.web import Request, Response, json_response


async def show(request: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del request
    return json_response({"status": "ok", "framework": "karu"})
