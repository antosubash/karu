"""Welcome and health ping handlers for the Karu starter application."""

from __future__ import annotations

import html

from karu import config
from karu.web import Request, Response
from karu.web import html as html_response
from karu.web import json as json_response


async def index(r: Request) -> Response:
    """Render the Karu Phase 1 welcome HTML page."""
    del r
    app_name = html.escape(config.current().app.name, quote=True)
    app_env = html.escape(config.current().app.env, quote=True)
    body = (
        "<!doctype html>"
        '<html lang="en">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{app_name}</title>"
        "</head>"
        "<body>"
        "<main>"
        f"<h1>{app_name}</h1>"
        "<p>An async-first, batteries-included Python web framework inspired by Laravel.</p>"
        f"<p>Environment: <strong>{app_env}</strong></p>"
        "</main>"
        "</body>"
        "</html>"
    )
    return html_response(body)


async def ping(r: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del r
    return json_response({"status": "ok", "framework": "karu"})
