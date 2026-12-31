"""Authentication, authorization policies, password resets, and OAuth2 social login."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from karu.auth.contracts import (
    Authenticatable,
    EmailVerifier,
    MustVerifyEmail,
    TwoFactorAuthenticatable,
    TwoFactorUpdater,
    Users,
)
from karu.auth.events import (
    Attempting,
    LoggedIn,
    LoggedOut,
    LoginFailed,
    LoginThrottled,
    PasswordReset,
    RecoveryCodesGenerated,
    RecoveryCodeUsed,
    TwoFactorChallenged,
    TwoFactorDisabled,
    TwoFactorEnabled,
    TwoFactorFailed,
    TwoFactorThrottled,
    Verified,
)
from karu.auth.guard import SessionGuard, hash_throttle_key, redirect_intended
from karu.auth.middleware import (
    PASSWORD_CONFIRM_ROUTE,
    PASSWORD_CONFIRMED_AT_KEY,
    Authenticate,
    RedirectIfAuthenticated,
    RequirePassword,
    RequireVerifiedEmail,
    confirm_password,
    password_confirmed_recently,
)
from karu.auth.policy import (
    Ability,
    Decision,
    GuestAbility,
    allow,
    allows,
    authorize,
    check_ability,
    denies,
    deny,
    deny_as_not_found,
    deny_with_status,
)
from karu.auth.token_scopes import (
    ApiToken,
    RequireTokenScopes,
    api_token,
    current_token,
    token_allows,
)
from karu.auth.two_factor import (
    TWO_FACTOR_CHALLENGE_KEY,
    TWO_FACTOR_CHALLENGE_ROUTE,
    TWO_FACTOR_SETUP_KEY,
    TwoFactorCredentials,
    TwoFactorRequiredError,
    TwoFactorSetup,
    challenged_user,
    complete_two_factor_challenge,
    confirm_two_factor,
    disable_two_factor,
    enable_two_factor,
    generate_two_factor_credentials,
    has_two_factor,
    pending_two_factor_setup,
    regenerate_recovery_codes,
    verify_two_factor,
)
from karu.auth.via import (
    AUTH_PENDING_COOKIES_KEY,
    AUTH_USER_SCOPE_KEY,
    AUTH_VIA_REMEMBER_SCOPE_KEY,
    ViaGuard,
    apply_pending_auth_cookies,
    check,
    id,
    queue_auth_cookie,
    require_user,
    set_current_user,
    user,
    via,
    via_remember,
    with_user,
)

if TYPE_CHECKING:
    from karu.auth.passwords import (
        PasswordBroker,
        create_password_reset_tokens_table,
        hash_email,
        hash_reset_token,
        send_verification_email,
        signed_verification_url,
        verify_email_request,
    )
    from karu.auth.tokens import ApiTokens, NewApiToken, create_api_tokens_table
    from karu.auth.users import ModelUsers, hash_remember_token

_LAZY_PASSWORDS = frozenset(
    {
        "PasswordBroker",
        "create_password_reset_tokens_table",
        "hash_email",
        "hash_reset_token",
        "send_verification_email",
        "signed_verification_url",
        "verify_email_request",
    }
)
_LAZY_TOKENS = frozenset({"ApiTokens", "NewApiToken", "create_api_tokens_table"})
_LAZY_USERS = frozenset({"ModelUsers", "hash_remember_token"})


# Hidden from type checkers, which would read any name as ``Any``.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        if name in _LAZY_PASSWORDS:
            from karu.auth import passwords as _passwords

            return getattr(_passwords, name)
        if name in _LAZY_TOKENS:
            from karu.auth import tokens as _tokens

            return getattr(_tokens, name)
        if name in _LAZY_USERS:
            from karu.auth import users as _users

            return getattr(_users, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AUTH_PENDING_COOKIES_KEY",
    "AUTH_USER_SCOPE_KEY",
    "AUTH_VIA_REMEMBER_SCOPE_KEY",
    "PASSWORD_CONFIRMED_AT_KEY",
    "PASSWORD_CONFIRM_ROUTE",
    "TWO_FACTOR_CHALLENGE_KEY",
    "TWO_FACTOR_CHALLENGE_ROUTE",
    "TWO_FACTOR_SETUP_KEY",
    "Ability",
    "ApiToken",
    "ApiTokens",
    "Attempting",
    "Authenticatable",
    "Authenticate",
    "Decision",
    "EmailVerifier",
    "GuestAbility",
    "LoggedIn",
    "LoggedOut",
    "LoginFailed",
    "LoginThrottled",
    "ModelUsers",
    "MustVerifyEmail",
    "NewApiToken",
    "PasswordBroker",
    "PasswordReset",
    "RecoveryCodeUsed",
    "RecoveryCodesGenerated",
    "RedirectIfAuthenticated",
    "RequirePassword",
    "RequireTokenScopes",
    "RequireVerifiedEmail",
    "SessionGuard",
    "TwoFactorAuthenticatable",
    "TwoFactorChallenged",
    "TwoFactorCredentials",
    "TwoFactorDisabled",
    "TwoFactorEnabled",
    "TwoFactorFailed",
    "TwoFactorRequiredError",
    "TwoFactorSetup",
    "TwoFactorThrottled",
    "TwoFactorUpdater",
    "Users",
    "Verified",
    "ViaGuard",
    "allow",
    "allows",
    "api_token",
    "apply_pending_auth_cookies",
    "authorize",
    "challenged_user",
    "check",
    "check_ability",
    "complete_two_factor_challenge",
    "confirm_password",
    "confirm_two_factor",
    "create_api_tokens_table",
    "create_password_reset_tokens_table",
    "current_token",
    "denies",
    "deny",
    "deny_as_not_found",
    "deny_with_status",
    "disable_two_factor",
    "enable_two_factor",
    "generate_two_factor_credentials",
    "has_two_factor",
    "hash_email",
    "hash_remember_token",
    "hash_reset_token",
    "hash_throttle_key",
    "id",
    "password_confirmed_recently",
    "pending_two_factor_setup",
    "queue_auth_cookie",
    "redirect_intended",
    "regenerate_recovery_codes",
    "require_user",
    "send_verification_email",
    "set_current_user",
    "signed_verification_url",
    "token_allows",
    "user",
    "verify_email_request",
    "verify_two_factor",
    "via",
    "via_remember",
    "with_user",
]
