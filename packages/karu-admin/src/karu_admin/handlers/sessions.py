"""Signing in to the panel and out of it."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import unquote, urlsplit

from karu.auth import ModelUsers, redirect_intended, user
from karu.i18n import gettext as _
from karu.validation import ValidationError
from karu.view import view
from karu.web import Request, Response, redirect
from pydantic import BaseModel, StringConstraints

from karu_admin.setup import setup_state
from karu_admin.urls import address


class LoginForm(BaseModel):
    """What the sign-in form sends."""

    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    remember: bool = False


async def create(request: Request) -> Response:
    """Show the sign-in form, or redirect to first-run setup when no admin exists yet."""
    if user() is not None:
        return redirect(address("dashboard"))
    state, _ready = await setup_state(request.app)
    if state != "closed":
        return redirect(address("setup"))
    return view("admin::login", {"can_stay": can_stay(request)})


async def store(request: Request) -> Response:
    """Sign in with the app's own users. ``RequireAccess`` then decides on each page."""
    form = await request.validate(LoginForm)
    guard = request.app.session_guard
    found = await guard.attempt_throttled(
        request, form.email, form.password, remember=form.remember and can_stay(request)
    )
    if found is None:
        raise ValidationError(
            {"email": [_("These credentials don't match an account.")]},
            old_input={"email": form.email},
        )
    dashboard = address("dashboard")
    session = request.session
    if session is not None and not _within_panel(session.get("url.intended"), dashboard):
        session.pull("url.intended")
    return redirect_intended(request, dashboard)


async def destroy(request: Request) -> Response:
    """Sign out of this browser, from the app as well."""
    await request.app.session_guard.logout_current_device(request)
    return redirect(address("login"), status=303)


def can_stay(request: Request) -> bool:
    """Return whether the app's users have a place for the token behind "Stay signed in"."""
    users = request.app.users
    return not isinstance(users, ModelUsers) or users.remember_token_field is not None


def _within_panel(target: object, base: str) -> bool:
    """Return whether ``target``'s path is inside the panel at ``base``.

    Host and scheme safety are still enforced by ``redirect_intended()``; rejecting non-http(s)
    schemes and scheme-relative URLs here drops foreign targets cleanly too.
    """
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
