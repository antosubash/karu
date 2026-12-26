"""The greetings resource: a sample form with validation and a message."""

from __future__ import annotations

from typing import Annotated

from karu import inertia
from karu.i18n import gettext as _
from karu.validation import validate_request
from karu.web import Request, Response, redirect
from pydantic import BaseModel, StringConstraints


class GreetingForm(BaseModel):
    """What a visitor may send."""

    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]


async def store(request: Request) -> Response:
    """Greet the visitor on the next page."""
    form = await validate_request(request, GreetingForm)
    inertia.flash("status", _("Hello {name}!", name=form.name), request=request)
    return redirect("/", status=303)
