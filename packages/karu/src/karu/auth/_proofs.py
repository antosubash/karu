"""Signed proofs that a session or a remember cookie belongs to a user with their password."""

from __future__ import annotations

from datetime import datetime

from karu._internal.clock import ensure_utc
from karu._internal.json import encode_json
from karu._internal.signing import sign_message, verify_message
from karu.auth.contracts import Authenticatable, user_type_name
from karu.crypt.types import MissingKeyError
from karu.web.request import Request

__all__ = ["REMEMBER", "SESSION", "proves_login", "sign_login"]

_LOGIN_DOMAIN = "session-login"
SESSION, REMEMBER = "session", "remember"  # what a login proof is for


def _sign_keys(request: Request) -> tuple[bytes, ...]:
    encrypter = request.app.encrypter if request.app is not None else None
    if encrypter is None:
        raise MissingKeyError("SessionGuard signs logins with APP_KEY, which is not set.")
    return encrypter.sign_keys(domain=_LOGIN_DOMAIN)


def _login_message(u: Authenticatable, purpose: str) -> bytes:
    """What a login proof covers. It holds the password hash, so a new password ends every login,
    and the user type, so user 1 of one table is never taken for user 1 of another."""
    parts = [purpose, user_type_name(u), str(u.auth_id()), u.auth_password()]
    if not u.auth_password() and isinstance(made := getattr(u, "created_at", None), datetime):
        # Without a hash, only this tells the account from a later one that got the same id.
        parts.append(ensure_utc(made).isoformat())
    if purpose == REMEMBER:
        parts.append(u.remember_token() or "")  # so that logout() can cancel the cookies
    return encode_json(parts)


def sign_login(request: Request, u: Authenticatable, purpose: str) -> str:
    return sign_message(_sign_keys(request), _login_message(u, purpose))


def proves_login(request: Request, u: Authenticatable, purpose: str, proofs: object) -> bool:
    """Return True if one of ``proofs`` was signed for ``u`` with the password ``u`` has now."""
    if not isinstance(proofs, list):
        return False
    keys, message = _sign_keys(request), _login_message(u, purpose)
    return any(verify_message(keys, message, str(proof)) for proof in proofs)
