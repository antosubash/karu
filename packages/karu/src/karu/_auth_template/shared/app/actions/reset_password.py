"""Sets a new password with the token from a reset link."""

from __future__ import annotations

from karu import require_app
from karu.auth import PasswordBroker


async def reset_password(email: str, token: str, password: str) -> bool:
    """Return False for a wrong, used or expired token."""
    app = require_app()
    broker = PasswordBroker(app.db, app.users, app.hasher, events=app.events)
    return await broker.reset(email, token, password)
