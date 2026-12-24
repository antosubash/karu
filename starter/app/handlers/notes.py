"""Inertia web handlers for the starter app notes resource."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.models import Note
from karu import inertia, model
from karu.i18n import gettext as _
from karu.validation import ValidationError, validate_request
from karu.web import Request, Response, back, redirect


class NoteForm(BaseModel):
    """Validation schema for creating a note through the web Inertia form."""

    title: str = Field(default="", min_length=1, max_length=120, validate_default=True)
    body: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _require_non_blank_title(cls, value: object) -> object:
        if value is None:
            raise ValueError(_("Title is required."))
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError(_("Title is required."))
            return stripped
        return value


async def index(request: Request) -> Response:
    """Render the Inertia Notes page with persisted notes and CSRF token."""
    paginator = await model.query(Note).order_by("id", "desc").paginate(page=1, per_page=50)
    csrf_token = request.session.token() if request.session is not None else ""
    return await inertia.render(
        "Notes",
        {"notes": list(paginator.items), "csrf_token": csrf_token},
        request=request,
    )


async def store(request: Request) -> Response:
    """Validate and persist a note submitted via the Inertia web form."""
    try:
        form = await validate_request(request, NoteForm)
    except ValidationError as exc:
        if request.session is not None:
            request.session.flash_errors(exc.errors, bag=exc.bag)
            if exc.old_input:
                request.session.flash_input(exc.old_input)
        return back(request, fallback="/notes").with_status(303)
    await model.create(Note, {"title": form.title.strip(), "body": form.body})
    inertia.flash("status", _("Note saved."), request=request)
    return redirect("/notes", status=303)
