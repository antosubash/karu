"""JSON API handlers for the starter app notes resource."""

from __future__ import annotations

from app.handlers.notes import NoteForm
from app.models import Note
from karu import model
from karu.validation import validate_request
from karu.web import Request, Response, created, json_response


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


async def index(request: Request) -> Response:
    """List notes ordered newest first with length-aware pagination."""
    page_num = _parse_int(request.query_params.get("page"), 1)
    per_page = min(_parse_int(request.query_params.get("per_page"), 15), 100)
    paginator = (
        await model.query(Note).order_by("id", "desc").paginate(page=page_num, per_page=per_page)
    )
    return json_response(paginator.to_dict())


async def show(request: Request) -> Response:
    """Fetch a single note by route parameter."""
    note = await model.from_route(Note, request)
    return json_response(note)


async def store(request: Request) -> Response:
    """Create a new note row via JSON API and return it."""
    form = await validate_request(request, NoteForm)
    return created(await model.create(Note, form.model_dump()))
