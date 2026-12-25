"""JSON API handlers for the starter app notes resource."""

from __future__ import annotations

from sqlalchemy import select

from app.handlers.notes import NoteForm, NoteItem
from app.models import Note
from karu import db, orm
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
    query = select(Note).order_by(Note.id.desc())
    async with db.session(read_only=True) as session:
        paginator = await orm.paginate(session, query, page=page_num, per_page=per_page)
    return json_response(paginator.map(NoteItem.model_validate).to_dict())


async def show(request: Request) -> Response:
    """Fetch a single note by route parameter."""
    async with db.session(read_only=True) as session:
        note = await orm.from_route(session, Note, request)
    return json_response(NoteItem.model_validate(note))


async def store(request: Request) -> Response:
    """Create a new note row via JSON API and return it."""
    form = await validate_request(request, NoteForm)
    async with db.session() as session:
        session.add(note := Note(title=form.title, body=form.body))
    return created(NoteItem.model_validate(note))
