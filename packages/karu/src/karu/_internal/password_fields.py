"""Input names that hold a password: never trimmed, logged or sent back as old input."""

from __future__ import annotations

from typing import Any

__all__ = ["PASSWORD_FIELDS", "spelling"]

PASSWORD_FIELDS: frozenset[str] = frozenset(
    {
        "password",
        "password_confirmation",
        "current_password",
        "new_password",
        "new_password_confirmation",
    }
)

_NO_SEPARATORS = str.maketrans("", "", "-_")


def spelling(name: Any) -> str:
    """Return what ``new_password``, ``new-password`` and ``newPassword`` have in common."""
    name = str(name).lower()
    bare = name.lstrip("_")  # the form's own _method is not a field named method
    return name[: len(name) - len(bare)] + bare.translate(_NO_SEPARATORS)
