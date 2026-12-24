"""Default ``SessionGuard`` derived from ``Options.users`` (backs ``App.session_guard``)."""

from __future__ import annotations

from typing import Any

from karu.auth.guard import SessionGuard

__all__ = ["default_session_guard"]


def default_session_guard(app: Any) -> SessionGuard[Any]:
    """Build (once per App) the ``SessionGuard`` for ``Options.users``; backs ``App.session_guard``.

    ``Authenticate()`` / ``RedirectIfAuthenticated()`` without an explicit guard use this.
    Raises ``RuntimeError`` when ``Options.users`` is not configured.
    """
    guard: SessionGuard[Any] | None = getattr(app, "_session_guard", None)
    if guard is None:
        if app.users is None:
            raise RuntimeError(
                "App.session_guard requires Options(users=ModelUsers(...)) "
                "(or pass an explicit guard to Authenticate)."
            )
        guard = SessionGuard(app.users, hasher=app.hasher)
        app._session_guard = guard
    return guard
