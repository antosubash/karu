"""Minimal CRUD handlers for the starter app notes resource."""

from __future__ import annotations

from karu import date, db
from karu.web import Request, Response, created
from karu.web import json as json_response


async def index(r: Request) -> Response:
    """List notes ordered newest first."""
    del r
    rows = await db.table("notes").order_by("id", "desc").get()
    return json_response({"notes": rows})


async def store(r: Request) -> Response:
    """Create a new note row and return it."""
    payload = await r.json()
    title = str(payload.get("title", "")).strip()
    if not title:
        return json_response({"error": "title is required"}, status=422)
    body = payload.get("body")
    now = date.now()
    ts = now.isoformat() if db.current().dialect.name == "sqlite" else now
    res = await db.table("notes").insert(
        {"title": title, "body": body, "created_at": ts, "updated_at": ts},
        returning=("id", "title", "body"),
    )
    row = res.rows[0] if res.rows else {"id": res.lastrowid, "title": title, "body": body}
    return created(row)
