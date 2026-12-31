"""Authentication lifecycle event dataclasses dispatched via App.events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "Attempting",
    "LoggedIn",
    "LoggedOut",
    "LoginFailed",
    "LoginThrottled",
    "PasswordReset",
    "RecoveryCodeUsed",
    "RecoveryCodesGenerated",
    "TwoFactorChallenged",
    "TwoFactorDisabled",
    "TwoFactorEnabled",
    "TwoFactorFailed",
    "TwoFactorThrottled",
    "Verified",
]


@dataclass(frozen=True, slots=True)
class Attempting:
    """Dispatched before verifying login credentials."""

    email: str
    remember: bool = False


@dataclass(frozen=True, slots=True)
class LoggedIn:
    """Dispatched after a user successfully authenticates into a session."""

    user: Any
    remember: bool = False


@dataclass(frozen=True, slots=True)
class LoginFailed:
    """Dispatched when credential verification fails."""

    email: str
    user: Any = None


@dataclass(frozen=True, slots=True)
class LoginThrottled:
    """Dispatched when a login attempt is rejected by rate limiting before hashing."""

    email: str
    retry_after: float = 0.0


@dataclass(frozen=True, slots=True)
class LoggedOut:
    """Dispatched after a user session is terminated."""

    user: Any = None


@dataclass(frozen=True, slots=True)
class PasswordReset:
    """Dispatched after a password reset token is consumed and the password updated."""

    user: Any


@dataclass(frozen=True, slots=True)
class Verified:
    """Dispatched after a user's email address is marked verified."""

    user: Any


@dataclass(frozen=True, slots=True)
class TwoFactorChallenged:
    """Dispatched when password verification succeeds and a 2FA challenge is issued."""

    user: Any


@dataclass(frozen=True, slots=True)
class TwoFactorEnabled:
    """Dispatched after a user confirms two-factor authentication setup."""

    user: Any


@dataclass(frozen=True, slots=True)
class TwoFactorDisabled:
    """Dispatched after confirmed two-factor authentication is removed."""

    user: Any


@dataclass(frozen=True, slots=True)
class TwoFactorFailed:
    """Dispatched when a two-factor authenticator or recovery code is rejected."""

    user: Any


@dataclass(frozen=True, slots=True)
class TwoFactorThrottled:
    """Dispatched when two-factor verification exceeds the per-account rate limit."""

    user: Any
    retry_after: float = 0.0


@dataclass(frozen=True, slots=True)
class RecoveryCodesGenerated:
    """Dispatched when recovery codes are created on setup or regenerated."""

    user: Any


@dataclass(frozen=True, slots=True)
class RecoveryCodeUsed:
    """Dispatched when a single-use recovery code is consumed during authentication."""

    user: Any
    remaining: int = 0
