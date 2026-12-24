"""Authentication handlers for the starter app using SessionGuard and CSRF protection."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, StringConstraints

from app.models import User
from karu import db
from karu.auth import SessionGuard, apply_pending_auth_cookies
from karu.auth import user as auth_user
from karu.db import UniqueViolationError
from karu.hash import PasswordRule
from karu.i18n import gettext as _
from karu.validation import Password, Unique, ValidationError, field
from karu.web import Request, Response, UnauthorizedError, created, json_response, no_content

type Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=255, pattern=r"^[^@\s]+@[^@\s]+$"
    ),
]


class RegisterForm(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    email: Email
    password: str
    remember: bool = False


class LoginForm(BaseModel):
    email: Email
    password: str
    remember: bool = False


def guard(request: Request) -> SessionGuard[User]:
    """The app's session guard, derived from ``Options.users`` (see ``bootstrap.py``)."""
    return request.app.session_guard


async def csrf(request: Request) -> Response:
    """Issue a CSRF token bound to the current session."""
    return json_response({"csrf_token": request.session.token()})


async def register(request: Request) -> Response:
    """Create a new user account, hash its password, and start an authenticated session."""
    form = await request.validate(
        RegisterForm,
        field("email", Unique(User)),
        field("password", Password(PasswordRule().min(8).max(255))),
    )
    hashed = await request.app.hasher.make(form.password)
    account = User(name=form.name, email=form.email, password=hashed)
    try:
        async with db.session() as session:
            session.add(account)
    except UniqueViolationError as exc:  # someone else took the address since the check above
        raise ValidationError({"email": [_("The email has already been taken.")]}) from exc
    await guard(request).login(request, account, remember=form.remember)
    return apply_pending_auth_cookies(created(account))


async def login(request: Request) -> Response:
    """Authenticate an existing user with throttled constant-time password verification."""
    form = await request.validate(LoginForm)
    account = await guard(request).attempt_throttled(
        request, form.email, form.password, remember=form.remember
    )
    if account is None:
        raise UnauthorizedError(_("Invalid credentials."))
    return apply_pending_auth_cookies(json_response(account))


async def me(request: Request) -> Response:
    """Return the currently authenticated user."""
    del request
    return json_response(auth_user(User))


async def logout(request: Request) -> Response:
    """Invalidate the active session and clear the remember cookie."""
    await guard(request).logout(request)
    return apply_pending_auth_cookies(no_content())
