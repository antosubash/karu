"""Inertia web handlers for the starter app notes resource."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.models import Note
from karu import inertia, model
from karu.i18n import gettext as _
from karu.validation import validate_request
from karu.web import Request, Response, redirect


class NoteForm(BaseModel):
    """Validation schema for creating a note through the web form or the JSON API."""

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
    """Render the Inertia Notes page with persisted notes."""
    paginator = await model.query(Note).order_by("id", "desc").paginate(page=1, per_page=50)
    return await inertia.render("Notes", {"notes": paginator.items}, request=request)


async def store(request: Request) -> Response:
    """Validate and persist a note submitted via the Inertia web form."""
    form = await validate_request(request, NoteForm)
    await model.create(Note, form.model_dump())
    inertia.flash("status", _("Note saved."), request=request)
    return redirect("/notes", status=303)
