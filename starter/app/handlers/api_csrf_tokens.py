"""CSRF tokens for a client that signs in with the session."""

from __future__ import annotations

from karu.web import Request, Response, json_response


async def show(request: Request) -> Response:
    """Issue a CSRF token bound to the current session."""
    return json_response({"csrf_token": request.session.token()})
