"""Inertia web handlers for the starter app notes resource."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.models import Note
from app.models.note import BODY_LENGTH, TITLE_LENGTH
from karu import db, inertia, orm
from karu.i18n import gettext as _
from karu.validation import validate_request
from karu.web import Request, Response, redirect


class NoteForm(BaseModel):
    """Validation schema for creating a note through the web form or the JSON API."""

    title: str = Field(default="", min_length=1, max_length=TITLE_LENGTH, validate_default=True)
    body: str | None = Field(default=None, max_length=BODY_LENGTH)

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


class NoteItem(BaseModel):
    """What a client gets to see of a note."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    body: str | None
    created_at: datetime | None
    updated_at: datetime | None


async def index(request: Request) -> Response:
    """Render the Inertia Notes page with persisted notes."""
    async with db.session(read_only=True) as session:
        paginator = await orm.paginate(session, select(Note).order_by(Note.id.desc()), per_page=50)
    return await inertia.render(
        "Notes", {"notes": paginator.map(NoteItem.model_validate).items}, request=request
    )


async def store(request: Request) -> Response:
    """Validate and persist a note submitted via the Inertia web form."""
    form = await validate_request(request, NoteForm)
    async with db.session() as session:
        session.add(Note(title=form.title, body=form.body))
    inertia.flash("status", _("Note saved."), request=request)
    return redirect("/notes", status=303)
