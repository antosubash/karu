"""Password reset broker and SHA-256 signed email verification helpers (zero SHA-1)."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import inspect
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, Protocol

from karu._internal.clock import ensure_utc
from karu._internal.errors import InvalidSignatureError
from karu._internal.protocols import Clock
from karu.auth.contracts import (
    Authenticatable,
    EmailVerifier,
    MustVerifyEmail,
    authenticatable_type_error,
)
from karu.auth.events import PasswordReset, Verified
from karu.auth.users import Users
from karu.broadcast.access import disconnect_after_login_ends
from karu.dates import now as date_now
from karu.dates import parse as parse_date
from karu.db.connection import DB
from karu.db.dialect import validate_identifier
from karu.db.errors import DBError
from karu.db.query import Query
from karu.event.dispatcher import Dispatcher
from karu.hash.hasher import Hasher
from karu.pwa.push_devices import forget_devices
from karu.reverb.access import user_key
from karu.schema.blueprint import Blueprint
from karu.schema.runner import Schema
from karu.web.request import Request


class _VerifiableUser(Authenticatable, MustVerifyEmail, Protocol):
    pass


type SendResetHook = Callable[[Any, str, str], Awaitable[Any] | Any]
type SendVerificationHook = Callable[[Any, str], Awaitable[Any] | Any]

__all__ = [
    "PasswordBroker",
    "create_password_reset_tokens_table",
    "hash_email",
    "hash_reset_token",
    "send_verification_email",
    "signed_verification_url",
    "verify_email_request",
]


def hash_reset_token(raw_token: str, user_id: int | str) -> str:
    """Return the SHA-256 hex digest that is stored for a user's raw password reset token."""
    return hashlib.sha256(f"{user_id}:{raw_token}".encode()).hexdigest()


def hash_email(email: str) -> str:
    """Return the SHA-256 hex digest of a normalized email address."""
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


async def create_password_reset_tokens_table(
    schema: Schema,
    *,
    table: str = "password_reset_tokens",
) -> None:
    """Create the password_reset_tokens table storing SHA-256 hashed tokens."""
    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _bp(bp: Blueprint) -> None:
        bp.string("email", 255).primary()
        bp.string("token", 64)
        bp.timestamp_tz("created_at")

    await schema.create(tbl, _bp)


class PasswordBroker[U]:
    """Single-use, expiring SHA-256 password reset token broker."""

    def __init__(
        self,
        db: DB,
        users: Users[U],
        hasher: Hasher,
        *,
        table: str = "password_reset_tokens",
        expires_seconds: float = 3600.0,
        resend_seconds: float = 60.0,
        on_send_reset: SendResetHook | None = None,
        clock: Clock | None = None,
        events: Dispatcher | None = None,
    ) -> None:
        self._db = db
        self._users = users
        self._hasher = hasher
        self._table = validate_identifier(table)
        self._expires_seconds = max(1.0, float(expires_seconds))
        # An expired link must not hold up the next one.
        self._resend_seconds = min(max(0.0, float(resend_seconds)), self._expires_seconds)
        self._on_send_reset = on_send_reset
        self._clock = clock
        self._events = events

    def _now(self) -> datetime:
        return ensure_utc(self._clock.now()) if self._clock is not None else date_now()

    async def send_reset_link(
        self,
        email: str,
        url_builder: Callable[[str], str] | None = None,
    ) -> bool:
        """Create a single-use SHA-256 reset token and invoke on_send_reset callback.

        Return ``False`` when nothing was sent: the address has no account, or it got a link less
        than ``resend_seconds`` ago, which stays valid. Answer the same in every case.

        Queue the mail in ``on_send_reset``: sending it there makes the response slower for
        addresses that have an account, which gives them away.
        """
        normalized = email.strip().lower()
        found = await self._users.find_by_email(email)
        if found is None:
            return False
        if not isinstance(found, Authenticatable):
            raise authenticatable_type_error(found)
        raw_token = secrets.token_urlsafe(32)
        hashed = hash_reset_token(raw_token, found.auth_id())
        reset_url = url_builder(raw_token) if url_builder is not None else ""
        if not await self._store_token(normalized, hashed):
            return False
        if self._on_send_reset is not None:
            try:
                res = self._on_send_reset(found, raw_token, reset_url)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                # A cancelled send still counts, because the mail may already be on its way.
                await self._end_wait(normalized, hashed)
                raise
        return True

    def _tokens(self, email: str) -> Query:
        return self._db.table(self._table).where("email", email)

    async def _store_token(self, email: str, hashed: str) -> bool:
        """Store the token, unless the address got one less than ``resend_seconds`` ago.

        Each write checks and stores in one statement, so only one of several requests that
        arrive together, on any server, stores its token.
        """
        now = self._now()
        row = {"email": email, "token": hashed, "created_at": now}
        table = self._db.table(self._table)
        if not self._resend_seconds:
            await table.upsert([row], ["email"], update_cols=["token", "created_at"])
            return True
        cutoff = now - timedelta(seconds=self._resend_seconds)
        older = self._tokens(email).where("created_at", "<=", cutoff)
        if await older.update({"token": hashed, "created_at": now}):
            return True
        inserted = await table.upsert([row], ["email"])
        return inserted.rowcount == 1

    async def _end_wait(self, email: str, hashed: str) -> None:
        """Let the next request send at once. The link still works, in case its mail got out."""
        sent_before = self._now() - timedelta(seconds=self._resend_seconds)
        # When the database is what failed, the caller needs to see that error, not this one.
        with contextlib.suppress(DBError):
            await self._tokens(email).where("token", hashed).update({"created_at": sent_before})

    async def reset(self, email: str, raw_token: str, new_password: str) -> bool:
        """Set the password if the token is valid and unused. This ends all the user's logins."""
        normalized = email.strip().lower()
        if not normalized or not raw_token:
            return False
        row = await self._db.table(self._table).where("email", normalized).use_writer().first()
        if row is None:
            return False
        cutoff = self._now() - timedelta(seconds=self._expires_seconds)
        if parse_date(row["created_at"]) < cutoff:
            await self._db.table(self._table).where("email", normalized).delete()
            return False
        found = await self._users.find_by_email(email)
        if not isinstance(found, Authenticatable):
            return False
        stored_hash = str(row.get("token", ""))
        expected_hash = hash_reset_token(raw_token, found.auth_id())
        if not hmac.compare_digest(stored_hash.encode("utf-8"), expected_hash.encode("utf-8")):
            return False
        # Hash password BEFORE consuming the token so hashing failures never burn a valid token.
        hashed_pw = await self._hasher.make(new_password)
        async with self._db.transaction():
            deleted = await (
                self._db.table(self._table)
                .where("email", normalized)
                .where("token", expected_hash)
                .where("created_at", ">=", cutoff)
                .delete()
            )
            if deleted != 1:
                return False
            await self._users.update_password(found, hashed_pw)
            await self._users.update_remember_token(found, secrets.token_urlsafe(32))
        await disconnect_after_login_ends(user_key(found))
        await forget_devices(user_key(found))
        if self._events is not None:
            await self._events.dispatch(PasswordReset(user=found))
        return True


def signed_verification_url(
    app: Any,
    u: _VerifiableUser,
    route_name: str,
    *,
    expires: float = 3600.0,
) -> str:
    """Build a temporary signed email verification URL using a SHA-256 email digest."""
    url: str = app.urls.temporary_signed_route(
        route_name,
        expires,
        id=str(u.auth_id()),
        hash=hash_email(u.auth_email()),
    )
    return url


async def send_verification_email(
    app: Any,
    u: _VerifiableUser,
    route_name: str,
    on_send: SendVerificationHook,
    *,
    expires: float = 3600.0,
) -> str:
    """Generate a SHA-256 signed verification URL and deliver it via on_send."""
    url = signed_verification_url(app, u, route_name, expires=expires)
    res = on_send(u, url)
    if inspect.isawaitable(res):
        await res
    return url


async def verify_email_request(
    request: Request,
    u: _VerifiableUser,
    *,
    users: Users[Any] | None = None,
    events: Dispatcher | None = None,
) -> bool:
    """Verify signed URL and SHA-256 email hash, mark user verified, and emit Verified.

    ``users`` (by default ``Options.users``) stores the verification when it is an
    ``EmailVerifier``, as ``ModelUsers`` is. Otherwise only ``u.mark_email_as_verified()`` runs,
    and you save ``u``.
    """
    if request.app is None:
        raise InvalidSignatureError("Verification request requires an active App.")
    request.app.urls.verify_request(request)
    req_id = request.path_params.get("id") or request.query_params.get("id", "")
    req_hash = request.path_params.get("hash") or request.query_params.get("hash", "")
    if not hmac.compare_digest(req_id, str(u.auth_id())):
        raise InvalidSignatureError("Verification link user ID mismatch.")
    if not hmac.compare_digest(req_hash, hash_email(u.auth_email())):
        raise InvalidSignatureError("Verification link email hash mismatch.")
    if u.has_verified_email():
        return False
    provider = users if users is not None else request.app.users
    if isinstance(provider, EmailVerifier):
        if await provider.mark_email_as_verified(u) is False:
            raise InvalidSignatureError("Verification link email hash mismatch.")
    else:
        u.mark_email_as_verified()
    dispatcher = events if events is not None else getattr(request.app, "events", None)
    if dispatcher is not None:
        await dispatcher.dispatch(Verified(user=u))
    return True
