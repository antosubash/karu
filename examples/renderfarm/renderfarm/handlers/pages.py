"""Dashboard page (Jinja) that opens an EventSource per render, plus a ping."""

from __future__ import annotations

from karu.web import Request, Response, json


async def dashboard(r: Request) -> Response:
    return r.app.views.view("dashboard", {"title": "Render Farm"})


async def ping(r: Request) -> Response:
    del r
    return json({"status": "ok", "app": "renderfarm"})
