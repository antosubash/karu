"""Input names that hold a password: never trimmed, logged or sent back as old input."""

from __future__ import annotations

__all__ = ["PASSWORD_FIELDS"]

PASSWORD_FIELDS: frozenset[str] = frozenset(
    {
        "password",
        "password_confirmation",
        "current_password",
        "new_password",
        "new_password_confirmation",
    }
)
