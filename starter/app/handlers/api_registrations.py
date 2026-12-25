"""Signing up through the JSON API."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, StringConstraints

from app.handlers.api_current_users import UserItem
from app.models import User
from karu import db
from karu.auth import apply_pending_auth_cookies
from karu.db import UniqueViolationError
from karu.hash import PasswordRule
from karu.i18n import gettext as _
from karu.validation import Password, Unique, ValidationError, field, validate_request
from karu.web import Request, Response, created

type Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=255, pattern=r"^[^@\s]+@[^@\s]+$"
    ),
]


class RegistrationForm(BaseModel):
    """What a visitor sends to sign up."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    email: Email
    password: str
    remember: bool = False


async def store(request: Request) -> Response:
    """Create the account and start an authenticated session."""
    form = await validate_request(
        request,
        RegistrationForm,
        field("email", Unique(User)),
        field("password", Password(PasswordRule().min(8).max(255))),
    )
    hashed = await request.app.hasher.make(form.password)
    user = User(name=form.name, email=form.email, password=hashed)
    try:
        async with db.session() as session:
            session.add(user)
    except UniqueViolationError as exc:  # someone else took the address since the check above
        raise ValidationError({"email": [_("The email has already been taken.")]}) from exc
    await request.app.session_guard.login(request, user, remember=form.remember)
    return apply_pending_auth_cookies(created(UserItem.model_validate(user)))
