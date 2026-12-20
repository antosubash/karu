"""CRUD and Inertia web handlers for the starter app notes resource."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.models import Note
from karu import inertia, model
from karu.validation import ValidationError, validate_request
from karu.web import Request, Response, back, created, redirect
from karu.web import json as json_response


class NoteForm(BaseModel):
    """Validation schema for creating a note through the web Inertia form."""

    title: str = Field(default="", min_length=1, max_length=120, validate_default=True)
    body: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _require_non_blank_title(cls, value: object) -> object:
        if value is None:
            raise ValueError("Title is required.")
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("Title is required.")
            return stripped
        return value


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


async def index(r: Request) -> Response:
    """List notes ordered newest first with length-aware pagination."""
    page_num = _parse_int(r.query_params.get("page"), 1)
    per_page = min(_parse_int(r.query_params.get("per_page"), 15), 100)
    paginator = (
        await model.query(Note).order_by("id", "desc").paginate(page=page_num, per_page=per_page)
    )
    return json_response(paginator.to_dict())


async def show(r: Request) -> Response:
    """Fetch a single note by route parameter."""
    note = await model.from_route(Note, r)
    return json_response(note)


async def store(r: Request) -> Response:
    """Create a new note row via JSON API and return it."""
    payload = await r.json()
    if not isinstance(payload, dict):
        return json_response({"error": "JSON object body is required"}, status=422)
    raw_title = payload.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if not title:
        return json_response({"error": "title is required"}, status=422)
    note = await model.create(Note, {"title": title, "body": payload.get("body")})
    return created(note)


async def page(r: Request) -> Response:
    """Render the Inertia Notes page with persisted notes and CSRF token."""
    paginator = await model.query(Note).order_by("id", "desc").paginate(page=1, per_page=50)
    csrf_token = r.session.token() if r.session is not None else ""
    return await inertia.render(
        "Notes",
        {"notes": list(paginator.items), "csrf_token": csrf_token},
        r=r,
    )


async def store_web(r: Request) -> Response:
    """Validate and persist a note submitted via the Inertia web form."""
    try:
        form = await validate_request(r, NoteForm)
    except ValidationError as exc:
        if r.session is not None:
            r.session.flash_errors(exc.errors, bag=exc.bag)
            if exc.old_input:
                r.session.flash_input(exc.old_input)
        return back(r, fallback="/notes").with_status(303)
    await model.create(Note, {"title": form.title.strip(), "body": form.body})
    inertia.flash("status", "Note saved.", r=r)
    return redirect("/notes", status=303)
