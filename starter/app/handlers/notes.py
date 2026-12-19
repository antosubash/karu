"""CRUD handlers for the starter app notes resource using karu.model."""

from __future__ import annotations

from app.models import Note
from karu import model
from karu.web import Request, Response, created
from karu.web import json as json_response


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


async def index(r: Request) -> Response:
    """List notes ordered newest first with length-aware pagination."""
    page = _parse_int(r.query_params.get("page"), 1)
    per_page = min(_parse_int(r.query_params.get("per_page"), 15), 100)
    paginator = (
        await model.query(Note).order_by("id", "desc").paginate(page=page, per_page=per_page)
    )
    return json_response(paginator.to_dict())


async def show(r: Request) -> Response:
    """Fetch a single note by route parameter."""
    note = await model.from_route(Note, r)
    return json_response(note)


async def store(r: Request) -> Response:
    """Create a new note row and return it."""
    payload = await r.json()
    title = str(payload.get("title", "")).strip()
    if not title:
        return json_response({"error": "title is required"}, status=422)
    note = await model.create(Note, {"title": title, "body": payload.get("body")})
    return created(note)
