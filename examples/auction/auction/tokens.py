"""Stateless bearer tokens built on ``karu.crypt`` (AES-256-GCM, domain separated)."""

from __future__ import annotations

from auction.models import User
from karu import crypt, date, model
from karu.web import Request

TOKEN_DOMAIN = "auction.token"  # noqa: S105 - AAD domain label, not a secret


def issue_token(user: User, ttl: int) -> str:
    """Encrypt ``<user_id>:<expires_epoch>`` for ``user``."""
    expires = int(date.now().timestamp()) + ttl
    return crypt.encrypt_string(f"{user.auth_id()}:{expires}", domain=TOKEN_DOMAIN)


async def user_from_token(token: str | None) -> User | None:
    """Return the user a token belongs to, or ``None`` if invalid / expired / unknown."""
    if not token:
        return None
    try:
        raw = crypt.decrypt_string(token, domain=TOKEN_DOMAIN)
        uid_s, _, exp_s = raw.partition(":")
        uid, exp = int(uid_s), int(exp_s)
    except (crypt.CryptError, ValueError):
        return None
    if exp < int(date.now().timestamp()):
        return None
    return await model.find(User, uid)


async def resolve_bearer(r: Request) -> User | None:
    """``karu.auth.via`` resolver: ``Authorization: Bearer <token>``."""
    return await user_from_token(r.bearer_token())
