"""Authentication service: one ``SessionGuard`` over ``ModelUsers`` shared by routes."""

from __future__ import annotations

from dataclasses import dataclass, field

from kanban.models import User
from karu.auth import ModelUsers, SessionGuard, ViaGuard, via
from karu.auth import user as auth_user


def _guard() -> SessionGuard[User]:
    return SessionGuard(ModelUsers(User, remember_token_col="remember_token_hash"))  # noqa: S106


@dataclass(slots=True)
class AuthService:
    """Registered via ``Options(services=...)``; resolve with ``services_of(AuthService)``."""

    guard: SessionGuard[User] = field(default_factory=_guard)

    def optional(self) -> ViaGuard:
        """Middleware that resolves the session user if any (guest pages still render)."""
        return via(self.guard.authenticate_request).optional()


def current_user() -> User:
    """The authenticated user of the active request (``Authenticate`` guarantees one)."""
    found = auth_user(User)
    if found is None:
        raise RuntimeError("current_user() called outside an authenticated route.")
    return found
