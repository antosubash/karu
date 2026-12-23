"""Explicit authentication and email-verification protocols (no field reflection)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

__all__ = ["Authenticatable", "MustVerifyEmail", "Users", "authenticatable_type_error"]

_AUTHENTICATABLE_METHODS: tuple[str, ...] = (
    "auth_id",
    "auth_password",
    "remember_token",
    "set_remember_token",
)


def authenticatable_type_error(obj: object) -> TypeError:
    """Build a TypeError naming any missing Authenticatable protocol method(s) on obj."""
    missing = [name for name in _AUTHENTICATABLE_METHODS if not callable(getattr(obj, name, None))]
    detail = f" (missing: {', '.join(missing)})" if missing else ""
    return TypeError(f"User {type(obj).__name__} must implement Authenticatable{detail}.")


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


@runtime_checkable
class Users[U](Protocol):
    """Repository protocol abstracting user lookup and credential updates."""

    async def find_by_id(self, user_id: int | str) -> U | None: ...

    async def find_by_email(self, email: str) -> U | None: ...

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> U | None: ...

    async def update_remember_token(self, user: U, raw_token: str | None) -> None: ...

    async def update_password(self, user: U, hashed_password: str) -> None: ...
