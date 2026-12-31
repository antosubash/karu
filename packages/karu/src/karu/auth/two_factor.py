"""TOTP two-factor authentication setup flow, login challenges, and verification."""

from __future__ import annotations

import base64
import math
import secrets
from datetime import datetime
from typing import Any

from karu._internal.clock import clock_timestamp
from karu._internal.errors import (
    ConflictError,
    TooManyAttemptsError,
    UnauthorizedError,
    ValidationError,
)
from karu._internal.json import decode_json, encode_json_str
from karu._internal.scope import reading_from_primary
from karu.auth._proofs import SESSION, proves_login, sign_login
from karu.auth._totp import (
    TOTP_SECRET_BYTES,
    encode_secret,
    generate_recovery_codes,
    generate_secret,
    match_totp,
    totp_code_at,
)
from karu.auth._two_factor_types import (
    TwoFactorCredentials,
    TwoFactorRequiredError,
    TwoFactorSetup,
    generate_two_factor_credentials,
)
from karu.auth.contracts import (
    Authenticatable,
    TwoFactorAuthenticatable,
    TwoFactorUpdater,
    Users,
    user_type_name,
)
from karu.auth.events import (
    RecoveryCodesGenerated,
    RecoveryCodeUsed,
    TwoFactorChallenged,
    TwoFactorDisabled,
    TwoFactorEnabled,
    TwoFactorFailed,
    TwoFactorThrottled,
)
from karu.auth.via import set_current_user
from karu.auth.via import user as current_user
from karu.broadcast.access import disconnect_after_login_ends
from karu.crypt.encrypter import Encrypter
from karu.crypt.types import MissingKeyError
from karu.dates import now as current_time
from karu.reverb.access import user_key
from karu.web.request import Request

__all__ = [
    "TWO_FACTOR_CHALLENGE_KEY",
    "TWO_FACTOR_CHALLENGE_LIFETIME",
    "TWO_FACTOR_CHALLENGE_ROUTE",
    "TWO_FACTOR_SETUP_KEY",
    "TwoFactorCredentials",
    "TwoFactorRequiredError",
    "TwoFactorSetup",
    "begin_two_factor_challenge",
    "challenged_user",
    "complete_two_factor_challenge",
    "confirm_two_factor",
    "decrypt_pending_setup_code",
    "disable_two_factor",
    "enable_two_factor",
    "generate_two_factor_credentials",
    "has_two_factor",
    "pending_two_factor_setup",
    "regenerate_recovery_codes",
    "verify_two_factor",
]

TWO_FACTOR_CHALLENGE_KEY = "_two_factor_challenge"
TWO_FACTOR_SETUP_KEY = "_two_factor_setup"
TWO_FACTOR_CHALLENGE_ROUTE = "two-factor.challenge"
TWO_FACTOR_CHALLENGE_LIFETIME = 600  # 10 minutes
_INVALID_CODE_MESSAGE = "The provided two-factor authentication code was invalid."
_EXPIRED_LOGIN_MESSAGE = "Your login has expired. Please log in again."
_TWO_FACTOR_RATE_LIMIT = 5
_TWO_FACTOR_RATE_WINDOW = 60.0
_TWO_FACTOR_SETUP_AAD = b"karu:two-factor-setup"


def has_two_factor(u: object) -> bool:
    """Return True if ``u`` implements ``TwoFactorAuthenticatable`` and has confirmed 2FA."""
    if not isinstance(u, TwoFactorAuthenticatable):
        return False
    return u.two_factor_credentials() is not None


def _require_encrypter(request: Request) -> Encrypter:
    encrypter = getattr(request.app, "encrypter", None)
    if encrypter is None:
        raise MissingKeyError("Two-factor authentication requires APP_KEY to be configured.")
    return encrypter


def _resolve_guard(request: Request, guard: Any = None) -> Any:
    if guard is not None:
        return guard
    if request.app is None or getattr(request.app, "users", None) is None:
        raise RuntimeError(
            "Two-factor authentication requires Options(users=...) or an explicit SessionGuard."
        )
    return request.app.session_guard


def _require_session(request: Request, caller: str) -> Any:
    sess = request.session
    if sess is None:
        raise RuntimeError(f"{caller}() requires StartSession middleware on this route.")
    return sess


def _require_two_factor_user(u: object) -> TwoFactorAuthenticatable:
    if not isinstance(u, TwoFactorAuthenticatable):
        raise TypeError(
            f"{type(u).__name__} must implement TwoFactorAuthenticatable "
            "(two_factor_credentials() and two_factor_account())."
        )
    return u


def _require_updater(users: Any) -> TwoFactorUpdater[Any]:
    if not isinstance(users, TwoFactorUpdater):
        raise TypeError(
            f"{type(users).__name__} must implement TwoFactorUpdater (update_two_factor())."
        )
    return users


def _invalid_code_error() -> ValidationError:
    return ValidationError({"code": [_INVALID_CODE_MESSAGE]})


async def _dispatch(request: Request, event: Any) -> None:
    events = getattr(request.app, "events", None)
    if events is not None:
        await events.dispatch(event)


async def _check_rate_limit(request: Request, u: Authenticatable, purpose: str) -> str:
    limiter = getattr(request.app, "rate_limiter", None)
    key = f"two_factor:{purpose}:{user_type_name(u)}:{u.auth_id()}"
    if limiter is None:
        return key
    quota = await limiter.attempt(key, _TWO_FACTOR_RATE_LIMIT, _TWO_FACTOR_RATE_WINDOW)
    if not quota.allowed:
        await _dispatch(request, TwoFactorThrottled(user=u, retry_after=quota.retry_after))
        locked = TooManyAttemptsError(
            retry_after=max(1, math.ceil(quota.retry_after)),
            field="code",
        )
        locked.old_input = {}
        raise locked
    return key


async def _clear_rate_limit(request: Request, key: str) -> None:
    limiter = getattr(request.app, "rate_limiter", None)
    if limiter is not None:
        await limiter.clear(key)


def _encrypt_setup(encrypter: Encrypter, account: str, secret: bytes, *, owner: str) -> str:
    raw = encode_json_str(
        {"account": account, "secret": base64.b64encode(secret).decode("ascii"), "owner": owner}
    )
    return encrypter.encrypt_string(raw, aad=_TWO_FACTOR_SETUP_AAD)


def _decrypt_setup(encrypter: Encrypter, payload: str) -> tuple[str, bytes, str | None]:
    data = decode_json(encrypter.decrypt_string(payload, aad=_TWO_FACTOR_SETUP_AAD))
    if not isinstance(data, dict):
        raise ValueError("Invalid pending two-factor setup payload.")
    account = str(data["account"])
    secret = base64.b64decode(str(data["secret"]), validate=True)
    if len(secret) != TOTP_SECRET_BYTES:
        raise ValueError("Invalid pending two-factor setup secret length.")
    owner = data.get("owner")
    return account, secret, (str(owner) if owner is not None else None)


def decrypt_pending_setup_code(
    encrypter: Encrypter, payload: str, *, at: datetime | None = None
) -> str:
    """Decrypt a session's pending setup payload and return its current 6-digit TOTP code."""
    _, secret, _ = _decrypt_setup(encrypter, payload)
    return totp_code_at(secret, at)


async def begin_two_factor_challenge(
    request: Request,
    guard: Any,
    u: Authenticatable,
    *,
    remember: bool = False,
) -> None:
    """Clear any active login, store a 10-minute challenge, and raise TwoFactorRequiredError."""
    from karu.auth._login import remember_login

    sess = _require_session(request, "begin_two_factor_challenge")
    former = guard._session_user_key(request)
    if former is not None:
        await disconnect_after_login_ends(former)
    sess.regenerate(destroy_old=True)
    sess.user_id = None
    sess.forget("_login")
    sess.forget("auth.password_confirmed_at")
    sess.forget(TWO_FACTOR_SETUP_KEY)
    guard._queue_forget_cookie(request)
    set_current_user(None)
    remember_login(None, None)

    sess.put(
        TWO_FACTOR_CHALLENGE_KEY,
        {
            "id": u.auth_id(),
            "proof": sign_login(request, u, SESSION),
            "remember": bool(remember),
            "expires": int(clock_timestamp()) + TWO_FACTOR_CHALLENGE_LIFETIME,
        },
    )
    await _dispatch(request, TwoFactorChallenged(user=u))

    redirect_to = "/two-factor-challenge"
    if request.app is not None and request.app.urls.has(TWO_FACTOR_CHALLENGE_ROUTE):
        redirect_to = request.app.url_for(TWO_FACTOR_CHALLENGE_ROUTE)
    raise TwoFactorRequiredError(redirect_to=redirect_to)


async def _load_challenged(request: Request, guard: Any) -> tuple[Any | None, bool]:
    sess = _require_session(request, "challenged_user")
    raw = sess.get(TWO_FACTOR_CHALLENGE_KEY)
    if not isinstance(raw, dict) or raw.get("id") is None:
        return None, False

    expires = float(raw.get("expires", 0))
    if clock_timestamp() < expires:
        with reading_from_primary():
            found = await guard._load_user(raw["id"])
        if (
            found is not None
            and has_two_factor(found)
            and proves_login(request, found, SESSION, [raw.get("proof", "")])
        ):
            return found, bool(raw.get("remember", False))

    sess.forget(TWO_FACTOR_CHALLENGE_KEY)
    sess.flash("status", _EXPIRED_LOGIN_MESSAGE)
    return None, False


async def challenged_user(request: Request, *, guard: Any = None) -> Any | None:
    """Return the user waiting to finish a 2FA login challenge in the session, or None."""
    resolved = _resolve_guard(request, guard)
    found, _ = await _load_challenged(request, resolved)
    return found


async def _consume_code(
    request: Request,
    updater: TwoFactorUpdater[Any],
    u: Authenticatable,
    code: str,
) -> Any:
    key = await _check_rate_limit(request, u, "login")
    tf = _require_two_factor_user(u)
    existing = tf.two_factor_credentials()
    if not isinstance(existing, TwoFactorCredentials):
        raise _invalid_code_error()

    creds = existing.clone()
    kind = creds.consume(code)
    if kind is None:
        await _dispatch(request, TwoFactorFailed(user=u))
        raise _invalid_code_error()

    updated = await updater.update_two_factor(u, creds, expected_payload=existing.payload)
    if updated is None:
        await _dispatch(request, TwoFactorFailed(user=u))
        raise _invalid_code_error()

    await _clear_rate_limit(request, key)
    if kind == "recovery":
        await _dispatch(
            request,
            RecoveryCodeUsed(user=updated, remaining=len(creds.recovery_codes())),
        )
    return updated


async def complete_two_factor_challenge(request: Request, code: str, *, guard: Any = None) -> Any:
    """Verify the submitted TOTP or recovery code and complete login for the challenged user."""
    resolved = _resolve_guard(request, guard)
    sess = _require_session(request, "complete_two_factor_challenge")
    found, remember = await _load_challenged(request, resolved)
    if found is None:
        raise UnauthorizedError("Authentication required.")

    updater = _require_updater(resolved._users)
    updated = await _consume_code(request, updater, found, code)
    sess.forget(TWO_FACTOR_CHALLENGE_KEY)
    await resolved.login(request, updated, remember=remember)
    return updated


async def verify_two_factor[U: Authenticatable](
    request: Request,
    u: U | None,
    code: str,
    *,
    users: Users[U] | None = None,
) -> U:
    """Verify a TOTP or recovery code for ``u`` without requiring a browser session."""
    if u is None:
        raise _invalid_code_error()
    provider = users if users is not None else getattr(request.app, "users", None)
    if provider is None:
        raise RuntimeError(
            "verify_two_factor() requires Options(users=...) or an explicit users provider."
        )
    updater = _require_updater(provider)
    updated: U = await _consume_code(request, updater, u, code)
    return updated


async def _authenticated_for_two_factor(
    request: Request, resolved: Any, *, explicit_guard: bool = False
) -> Any:
    if explicit_guard:
        found = await resolved.authenticate_request(request)
    else:
        found = current_user()
        if found is None:
            found = await resolved.authenticate_request(request)
    if found is None or not isinstance(found, Authenticatable):
        raise UnauthorizedError("Authentication required.")
    return await resolved._load_current(found)


async def enable_two_factor(request: Request, *, guard: Any = None) -> None:
    """Start pending two-factor setup in the session (no-op if already started or enabled)."""
    resolved = _resolve_guard(request, guard)
    sess = _require_session(request, "enable_two_factor")
    u = await _authenticated_for_two_factor(request, resolved, explicit_guard=guard is not None)
    tf = _require_two_factor_user(u)
    if tf.two_factor_credentials() is not None:
        return
    encrypter = _require_encrypter(request)
    owner = user_key(u)
    existing_payload = sess.get(TWO_FACTOR_SETUP_KEY)
    if isinstance(existing_payload, str) and existing_payload:
        try:
            _, _, existing_owner = _decrypt_setup(encrypter, existing_payload)
        except Exception:
            existing_owner = None
        if existing_owner == owner:
            return
    payload = _encrypt_setup(encrypter, tf.two_factor_account(), generate_secret(), owner=owner)
    sess.put(TWO_FACTOR_SETUP_KEY, payload)


async def pending_two_factor_setup(request: Request, *, guard: Any = None) -> TwoFactorSetup | None:
    """Return the pending ``TwoFactorSetup`` from the session, or None if not started."""
    resolved = _resolve_guard(request, guard)
    sess = _require_session(request, "pending_two_factor_setup")
    payload = sess.get(TWO_FACTOR_SETUP_KEY)
    if not isinstance(payload, str) or not payload:
        return None
    u = await _authenticated_for_two_factor(request, resolved, explicit_guard=guard is not None)
    encrypter = _require_encrypter(request)
    account, secret, owner = _decrypt_setup(encrypter, payload)
    if owner != user_key(u):
        sess.forget(TWO_FACTOR_SETUP_KEY)
        return None
    issuer = getattr(getattr(request.app, "config", None), "app", None)
    app_name = str(getattr(issuer, "name", "Karu") or "Karu")
    return TwoFactorSetup(secret_b32=encode_secret(secret), account=account, issuer=app_name)


async def confirm_two_factor(request: Request, code: str, *, guard: Any = None) -> Any:
    """Confirm pending two-factor setup with the first TOTP code and generate recovery codes."""
    resolved = _resolve_guard(request, guard)
    sess = _require_session(request, "confirm_two_factor")
    u = await _authenticated_for_two_factor(request, resolved, explicit_guard=guard is not None)
    tf = _require_two_factor_user(u)

    payload = sess.get(TWO_FACTOR_SETUP_KEY)
    if not isinstance(payload, str) or not payload:
        raise _invalid_code_error()

    key = await _check_rate_limit(request, u, "setup")
    if tf.two_factor_credentials() is not None:
        raise _invalid_code_error()

    encrypter = _require_encrypter(request)
    _, secret, owner = _decrypt_setup(encrypter, payload)
    if owner != user_key(u):
        sess.forget(TWO_FACTOR_SETUP_KEY)
        raise _invalid_code_error()
    step = match_totp(secret, code)
    if step is None:
        raise _invalid_code_error()

    creds = TwoFactorCredentials(
        secret=secret,
        recovery_codes=generate_recovery_codes(),
        enabled_at=current_time(),
        last_step=step,
    )
    updater = _require_updater(resolved._users)
    updated = await updater.update_two_factor(u, creds, expected_payload=None)
    if updated is None:
        raise ConflictError("Your two-factor settings changed. Please try again.")

    sess.forget(TWO_FACTOR_SETUP_KEY)
    await _clear_rate_limit(request, key)
    await resolved._start_session(request, updated)
    await disconnect_after_login_ends(user_key(updated))
    set_current_user(updated)
    await _dispatch(request, TwoFactorEnabled(user=updated))
    await _dispatch(request, RecoveryCodesGenerated(user=updated))
    return updated


async def regenerate_recovery_codes(request: Request, *, guard: Any = None) -> Any:
    """Replace all eight recovery codes for the authenticated user."""
    resolved = _resolve_guard(request, guard)
    _require_session(request, "regenerate_recovery_codes")
    u = await _authenticated_for_two_factor(request, resolved, explicit_guard=guard is not None)
    tf = _require_two_factor_user(u)
    existing = tf.two_factor_credentials()
    if not isinstance(existing, TwoFactorCredentials):
        return u

    creds = existing.clone()
    creds.regenerate_recovery_codes()
    updater = _require_updater(resolved._users)
    updated = await updater.update_two_factor(u, creds, expected_payload=existing.payload)
    if updated is None:
        raise ConflictError("Your two-factor settings changed. Please try again.")

    set_current_user(updated)
    await _dispatch(request, RecoveryCodesGenerated(user=updated))
    return updated


async def disable_two_factor(request: Request, *, guard: Any = None) -> Any:
    """Cancel pending setup or remove confirmed 2FA credentials and rotate remember token."""
    resolved = _resolve_guard(request, guard)
    sess = _require_session(request, "disable_two_factor")
    u = await _authenticated_for_two_factor(request, resolved, explicit_guard=guard is not None)
    tf = _require_two_factor_user(u)

    sess.forget(TWO_FACTOR_SETUP_KEY)
    existing = tf.two_factor_credentials()
    if not isinstance(existing, TwoFactorCredentials):
        return u

    updater = _require_updater(resolved._users)
    new_token = secrets.token_urlsafe(32)
    updated = await updater.update_two_factor(
        u,
        None,
        expected_payload=existing.payload,
        rotate_remember_token=new_token,
    )
    if updated is None:
        raise ConflictError("Your two-factor settings changed. Please try again.")

    await resolved._start_session(request, updated)
    await disconnect_after_login_ends(user_key(updated))
    set_current_user(updated)
    await _dispatch(request, TwoFactorDisabled(user=updated))
    return updated
