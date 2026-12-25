"""Logging in and out through the JSON API."""

from __future__ import annotations

from pydantic import BaseModel

from app.handlers.api_current_users import UserItem
from app.handlers.api_registrations import Email
from karu.auth import apply_pending_auth_cookies
from karu.i18n import gettext as _
from karu.validation import validate_request
from karu.web import Request, Response, UnauthorizedError, json_response, no_content


class SessionForm(BaseModel):
    """What a visitor sends to log in."""

    email: Email
    password: str
    remember: bool = False


async def store(request: Request) -> Response:
    """Log in, with throttled constant-time password verification."""
    form = await validate_request(request, SessionForm)
    user = await request.app.session_guard.attempt_throttled(
        request, form.email, form.password, remember=form.remember
    )
    if user is None:
        raise UnauthorizedError(_("Invalid credentials."))
    return apply_pending_auth_cookies(json_response(UserItem.model_validate(user)))


async def destroy(request: Request) -> Response:
    """Invalidate the session and clear the remember cookie."""
    await request.app.session_guard.logout(request)
    return apply_pending_auth_cookies(no_content())
