"""Authentication handlers for the starter app using SessionGuard and CSRF protection."""

from __future__ import annotations

from typing import Any

from app.models import User
from karu import model
from karu.auth import ModelUsers, SessionGuard, apply_pending_auth_cookies
from karu.auth import user as auth_user
from karu.i18n import gettext as _
from karu.web import Request, Response, UnauthorizedError, created, json_response, no_content


def user_provider(db: Any = None) -> ModelUsers[User]:
    """Construct a ModelUsers provider scoped to db (or the active App's DB)."""
    return ModelUsers(User, remember_token_col="remember_token_hash", db=db)  # noqa: S106


def guard(request: Request) -> SessionGuard[User]:
    """The app's session guard, derived from ``Options.users`` (see ``bootstrap.py``)."""
    return request.app.session_guard


async def csrf(request: Request) -> Response:
    """Issue a CSRF token bound to the current session."""
    return json_response({"csrf_token": request.session.token()})


def _str_field(payload: dict[str, Any], key: str) -> str:
    val = payload.get(key)
    return val if isinstance(val, str) else ""


async def register(request: Request) -> Response:
    """Create a new user account, hash its password, and start an authenticated session."""
    payload = await request.json()
    if not isinstance(payload, dict):
        return json_response({"error": _("JSON object body is required")}, status=422)
    name = _str_field(payload, "name").strip()
    email = _str_field(payload, "email").strip().lower()
    password = _str_field(payload, "password")
    if not name or not email or not password:
        return json_response({"error": _("name, email, and password are required")}, status=422)
    users = user_provider(request.app.db)
    existing = await users.find_by_email(email)
    if existing is not None:
        return json_response({"error": _("email already registered")}, status=422)
    hashed = await request.app.hasher.make(password)
    account = await model.create(User, {"name": name, "email": email, "password": hashed})
    await guard(request).login(request, account, remember=bool(payload.get("remember", False)))
    return apply_pending_auth_cookies(created(account))


async def login(request: Request) -> Response:
    """Authenticate an existing user with throttled constant-time password verification."""
    payload = await request.json()
    if not isinstance(payload, dict):
        return json_response({"error": _("JSON object body is required")}, status=422)
    email = _str_field(payload, "email").strip().lower()
    password = _str_field(payload, "password")
    remember = bool(payload.get("remember", False))
    account = await guard(request).attempt_throttled(request, email, password, remember=remember)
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
