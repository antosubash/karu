"""Signing in to the page builder and out of it."""

from __future__ import annotations

from typing import Annotated

from karu.auth import ModelUsers, redirect_intended, user
from karu.i18n import gettext as _
from karu.validation import ValidationError
from karu.view import view
from karu.web import Request, Response, abort, json_response, redirect
from pydantic import BaseModel, StringConstraints

from karu_pages.urls import address


class LoginForm(BaseModel):
    """Credentials sent by the sign-in form."""

    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    remember: bool = False


async def create(request: Request) -> Response:
    """Show the sign-in form."""
    if request.app.users is None:
        abort(403, _("Page builder sign-in requires Options(users=...) on the app."))
    if user() is not None:
        return redirect(address("index"))
    return view("pages::login", {"can_stay": _can_stay(request)})


async def store(request: Request) -> Response:
    """Sign in using the app's configured user provider."""
    if request.app.users is None:
        abort(403, _("Page builder sign-in requires Options(users=...) on the app."))
    form = await request.validate(LoginForm)
    guard = request.app.session_guard
    found = await guard.attempt_throttled(
        request, form.email, form.password, remember=form.remember and _can_stay(request)
    )
    if found is None:
        raise ValidationError(
            {"email": [_("These credentials don't match an account.")]},
            old_input={"email": form.email},
        )
    home = address("index")
    session = request.session
    if session is not None and not _within_prefix(session.get("url.intended"), home):
        session.pull("url.intended")
    return redirect_intended(request, home)


async def show(request: Request) -> Response:
    """Return the token the signed-in editor sends with changes, after a new sign-in."""
    return json_response({"csrf_token": request.session.token()})


async def destroy(request: Request) -> Response:
    """Sign out of this browser session."""
    if request.app.users is not None:
        await request.app.session_guard.logout_current_device(request)
    return redirect(address("login"), status=303)


def _can_stay(request: Request) -> bool:
    users = request.app.users
    return not isinstance(users, ModelUsers) or users.remember_token_field is not None


def _within_prefix(target: object, base: str) -> bool:
    from urllib.parse import unquote, urlsplit

    if not isinstance(target, str):
        return False
    stripped = target.strip()
    if stripped.startswith(("//", "\\\\", "/\\", "\\/")):
        return False
    try:
        parsed = urlsplit(stripped)
    except ValueError:
        return False
    if parsed.scheme and parsed.scheme.lower() not in ("http", "https"):
        return False
    if not parsed.scheme and parsed.netloc:
        return False
    path = unquote(parsed.path)
    if "\\" in path or ".." in path.split("/"):
        return False
    prefix = base.rstrip("/")
    if not prefix:
        return path.startswith("/")
    return path == prefix or path.startswith(f"{prefix}/")
