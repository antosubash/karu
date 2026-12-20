"""Authentication handlers for the starter app using SessionGuard and CSRF protection."""

from __future__ import annotations

from typing import Any

from app.models import User
from karu import model
from karu._internal.errors import UnauthorizedError
from karu._internal.scope import require_app
from karu.auth import Authenticate, ModelUsers, SessionGuard, apply_pending_auth_cookies
from karu.auth import user as auth_user
from karu.middleware.base import Next
from karu.session import DatabaseSessionStore
from karu.web import Request, Response, created, no_content
from karu.web import json as json_response


class LazyDatabaseSessionStore:
    """Delegates session persistence to the active App's DatabaseSessionStore."""

    def _store(self) -> DatabaseSessionStore:
        app = require_app("starter.auth.session_store")
        return DatabaseSessionStore(app.db, clock=app.clock)

    async def read(self, session_id: str) -> dict[str, Any] | None:
        return await self._store().read(session_id)

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        await self._store().write(
            session_id,
            data,
            lifetime,
            user_id=user_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    async def destroy(self, session_id: str) -> bool:
        return await self._store().destroy(session_id)

    async def gc(self) -> int:
        return await self._store().gc()

    async def invalidate_user_sessions(self, user_id: str | int) -> int:
        return await self._store().invalidate_user_sessions(user_id)


def user_provider(db: Any = None) -> ModelUsers[User]:
    """Construct a ModelUsers provider scoped to db (or the active App's DB)."""
    return ModelUsers(User, remember_token_col="remember_token_hash", db=db)  # noqa: S106


def session_store(app: Any = None) -> DatabaseSessionStore | LazyDatabaseSessionStore:
    """Construct a DatabaseSessionStore bound to app (or resolved lazily per scope)."""
    if app is not None:
        return DatabaseSessionStore(app.db, clock=app.clock)
    return LazyDatabaseSessionStore()


def guard(r: Request) -> SessionGuard[User]:
    """Construct a SessionGuard scoped to the current request's App."""
    return SessionGuard(user_provider(r.app.db), session_store=session_store(r.app))


class PerRequestAuthenticate:
    """Authentication middleware constructing a fresh SessionGuard per request."""

    async def handle(self, r: Request, next: Next) -> Response:
        return await Authenticate(guard(r)).handle(r, next)


async def csrf(r: Request) -> Response:
    """Issue a CSRF token bound to the current session."""
    return json_response({"csrf_token": r.session.token()})


def _str_field(payload: dict[str, Any], key: str) -> str:
    val = payload.get(key)
    return val if isinstance(val, str) else ""


async def register(r: Request) -> Response:
    """Create a new user account, hash its password, and start an authenticated session."""
    payload = await r.json()
    if not isinstance(payload, dict):
        return json_response({"error": "JSON object body is required"}, status=422)
    name = _str_field(payload, "name").strip()
    email = _str_field(payload, "email").strip().lower()
    password = _str_field(payload, "password")
    if not name or not email or not password:
        return json_response({"error": "name, email, and password are required"}, status=422)
    users = user_provider(r.app.db)
    existing = await users.find_by_email(email)
    if existing is not None:
        return json_response({"error": "email already registered"}, status=422)
    hashed = await r.app.hasher.make(password)
    account = await model.create(User, {"name": name, "email": email, "password": hashed})
    await guard(r).login(r, account, remember=bool(payload.get("remember", False)))
    return apply_pending_auth_cookies(created(account))


async def login(r: Request) -> Response:
    """Authenticate an existing user with throttled constant-time password verification."""
    payload = await r.json()
    if not isinstance(payload, dict):
        return json_response({"error": "JSON object body is required"}, status=422)
    email = _str_field(payload, "email").strip().lower()
    password = _str_field(payload, "password")
    remember = bool(payload.get("remember", False))
    account = await guard(r).attempt_throttled(r, email, password, remember=remember)
    if account is None:
        raise UnauthorizedError("Invalid credentials.")
    return apply_pending_auth_cookies(json_response(account))


async def me(r: Request) -> Response:
    """Return the currently authenticated user."""
    del r
    return json_response(auth_user(User))


async def logout(r: Request) -> Response:
    """Invalidate the active session and clear the remember cookie."""
    await guard(r).logout(r)
    return apply_pending_auth_cookies(no_content())
