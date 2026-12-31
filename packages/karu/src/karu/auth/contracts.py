"""Explicit authentication and email-verification protocols (no field reflection)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

__all__ = [
    "Authenticatable",
    "EmailVerifier",
    "MustVerifyEmail",
    "TwoFactorAuthenticatable",
    "TwoFactorUpdater",
    "Users",
    "authenticatable_type_error",
    "ensure_authenticatable_class",
    "user_type_name",
]

_AUTHENTICATABLE_METHODS: tuple[str, ...] = (
    "auth_id",
    "auth_password",
    "remember_token",
    "set_remember_token",
)


def authenticatable_type_error(obj: object) -> TypeError:
    """Build a TypeError naming any missing Authenticatable protocol method(s) on obj or class."""
    target_name = obj.__name__ if isinstance(obj, type) else type(obj).__name__
    missing = [name for name in _AUTHENTICATABLE_METHODS if not callable(getattr(obj, name, None))]
    detail = f" (missing: {', '.join(missing)})" if missing else ""
    return TypeError(f"{target_name} must implement Authenticatable{detail}.")


def ensure_authenticatable_class(model_cls: type[object]) -> None:
    """Raise TypeError immediately when ``model_cls`` does not implement Authenticatable."""
    if any(not callable(getattr(model_cls, name, None)) for name in _AUTHENTICATABLE_METHODS):
        raise authenticatable_type_error(model_cls)


def user_type_name(u: object) -> str:
    """Name the type of a logged-in user, to tell user 1 of one table from user 1 of another.

    Login proofs cover this name, so changing its form logs everyone out.
    """
    return f"{type(u).__module__}.{type(u).__qualname__}"


@runtime_checkable
class Authenticatable(Protocol):
    """Protocol implemented by user models participating in Karu session authentication."""

    def auth_id(self) -> int | str:
        """Return the stable unique identifier stored in sessions and remember cookies."""
        ...

    def auth_password(self) -> str:
        """Return the stored password hash; logins stop working when it changes."""
        ...

    def remember_token(self) -> str | None:
        """Return the stored remember token, if any; remember cookies are tied to it."""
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

    async def update_remember_token(self, user: U, raw_token: str | None) -> None: ...

    async def update_password(
        self, user: U, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        """Store the hash and return True, or return False if there was nothing to replace.

        With ``verified``, replace only that hash, and check it in the same step as the write: a
        password reset can commit at any moment before it.
        """
        ...


@runtime_checkable
class EmailVerifier[U](Protocol):
    """Optional ``Users`` capability that ``verify_email_request`` stores verifications with."""

    async def mark_email_as_verified(self, user: U) -> bool | None:
        """Mark ``user``'s email as verified and persist it.

        Return ``False`` and store nothing if another address than ``user``'s is stored, because
        it was changed meanwhile. Check it in the same transaction as the write.
        """
        ...


@runtime_checkable
class TwoFactorAuthenticatable(Protocol):
    """Protocol implemented by user models that support TOTP two-factor authentication."""

    def two_factor_credentials(self) -> Any | None:
        """Return the user's confirmed ``TwoFactorCredentials``, or ``None`` if not enabled."""
        ...

    def two_factor_account(self) -> str:
        """Return the account label (usually email) shown in authenticator apps."""
        ...


@runtime_checkable
class TwoFactorUpdater[U](Protocol):
    """Optional ``Users`` capability that atomically persists two-factor credential updates."""

    async def update_two_factor(
        self,
        user: U,
        credentials: Any | None,
        *,
        expected_payload: str | None = None,
        rotate_remember_token: str | None = None,
    ) -> U | None:
        """Store encrypted ``credentials`` (or ``None`` to disable) using compare-and-swap.

        Return the updated user, or ``None`` if the stored two-factor value changed concurrently.
        """
        ...
