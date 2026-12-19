"""Explicit authentication and email-verification protocols (no field reflection)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

__all__ = ["Authenticatable", "MustVerifyEmail"]


@runtime_checkable
class Authenticatable(Protocol):
    """Protocol implemented by user models participating in Karu session authentication."""

    def auth_id(self) -> int | str:
        """Return the stable unique identifier stored in sessions and remember cookies."""
        ...

    def auth_password(self) -> str:
        """Return the stored password hash for verification."""
        ...

    def remember_token(self) -> str | None:
        """Return the SHA-256 hashed remember token persisted for this user, if any."""
        ...

    def set_remember_token(self, token: str | None) -> None:
        """Set or clear the SHA-256 hashed remember token on this user."""
        ...


@runtime_checkable
class MustVerifyEmail(Protocol):
    """Protocol implemented by user models requiring signed email verification."""

    def auth_email(self) -> str:
        """Return the user's primary email address."""
        ...

    def has_verified_email(self) -> bool:
        """Return True if the user's email address has been verified."""
        ...

    def mark_email_as_verified(self) -> None:
        """Mark the user's email address as verified."""
        ...
