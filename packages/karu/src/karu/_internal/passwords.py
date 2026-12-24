"""Names of request fields that hold passwords."""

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
"""Never trimmed, and never kept as old input."""
