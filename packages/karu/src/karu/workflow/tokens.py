"""HMAC-SHA256 signed resume claim tokens for Karu durable workflows."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from karu import date as karu_date
from karu._internal.json import decode_json, encode_json_str
from karu.workflow.types import InvalidClaimTokenError, WorkflowError

__all__ = [
    "CLAIM_TOKEN_DOMAIN",
    "ClaimTokenPayload",
    "resolve_claim_sign_keys",
    "sign_claim_token",
    "verify_claim_token_raw",
]

CLAIM_TOKEN_DOMAIN = "workflow-claim-token"  # noqa: S105
_TOKEN_VERSION = "v1"  # noqa: S105
_MAC_BYTES = 32


@dataclass(frozen=True, slots=True)
class ClaimTokenPayload:
    """Verified payload extracted from a signed workflow resume claim token."""

    run_id: str
    signal_name: str
    expires_at: datetime


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> bytes:
    if not encoded.isascii():
        raise InvalidClaimTokenError("Malformed workflow claim token encoding.")
    padding = "=" * (-len(encoded) % 4)
    try:
        raw = base64.urlsafe_b64decode(encoded + padding)
    except (ValueError, binascii.Error) as exc:
        raise InvalidClaimTokenError("Malformed workflow claim token encoding.") from exc
    if _b64url_encode(raw) != encoded:
        raise InvalidClaimTokenError("Non-canonical workflow claim token encoding.")
    return raw


def resolve_claim_sign_keys(app: Any, encrypter: Any = None) -> tuple[bytes, ...]:
    """Return HKDF-derived signing subkeys from ``encrypter`` or ``app.encrypter``.

    Fails closed with ``WorkflowError`` when ``APP_KEY`` is missing.
    """
    enc = encrypter if encrypter is not None else getattr(app, "encrypter", None)
    sign_keys = getattr(enc, "sign_keys", None)
    if not callable(sign_keys):
        raise WorkflowError(
            "APP_KEY is required to sign or verify workflow claim tokens "
            "(no App Encrypter is configured)."
        )
    keys = tuple(sign_keys(domain=CLAIM_TOKEN_DOMAIN))
    if not keys:
        raise WorkflowError("No signing keys available for workflow claim tokens.")
    return keys


def _ensure_utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


def sign_claim_token(
    run_id: str,
    signal_name: str,
    expires_at: datetime,
    keys: Sequence[bytes],
) -> str:
    """Sign ``(run_id, signal_name, expires_at)`` using the primary HKDF-derived subkey."""
    if not keys:
        raise WorkflowError("No signing keys available for workflow claim tokens.")
    expires_utc = _ensure_utc(expires_at)
    payload_bytes = encode_json_str(
        {
            "r": run_id,
            "s": signal_name,
            "e": expires_utc.isoformat(),
        }
    ).encode("utf-8")
    b64_payload = _b64url_encode(payload_bytes)
    signing_input = f"{_TOKEN_VERSION}.{b64_payload}".encode("ascii")
    mac = hmac.new(keys[0], signing_input, hashlib.sha256).digest()
    return f"{_TOKEN_VERSION}.{b64_payload}.{_b64url_encode(mac)}"


def verify_claim_token_raw(
    token: str,
    keys: Sequence[bytes],
    *,
    now: datetime,
) -> ClaimTokenPayload:
    """Verify HMAC-SHA256 signature (supporting key rotation) and expiry of a claim token."""
    if not isinstance(token, str) or not token:
        raise InvalidClaimTokenError("Workflow claim token must be a non-empty string.")
    parts = token.split(".")
    if len(parts) != 3:
        raise InvalidClaimTokenError("Malformed workflow claim token.")
    version, b64_payload, b64_mac = parts
    if version != _TOKEN_VERSION or not b64_payload or not b64_mac or not b64_payload.isascii():
        raise InvalidClaimTokenError("Unsupported or malformed workflow claim token.")

    raw_mac = _b64url_decode(b64_mac)
    if len(raw_mac) != _MAC_BYTES:
        raise InvalidClaimTokenError("Invalid workflow claim token signature length.")

    signing_input = f"{version}.{b64_payload}".encode("ascii")
    if not any(
        hmac.compare_digest(hmac.new(key, signing_input, hashlib.sha256).digest(), raw_mac)
        for key in keys
    ):
        raise InvalidClaimTokenError("Invalid workflow claim token signature.")

    try:
        raw_payload = _b64url_decode(b64_payload).decode("utf-8")
        data = decode_json(raw_payload)
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidClaimTokenError("Malformed workflow claim token payload.") from exc

    if not isinstance(data, dict):
        raise InvalidClaimTokenError("Malformed workflow claim token payload.")
    run_id = data.get("r")
    signal_name = data.get("s")
    raw_exp = data.get("e")
    if (
        not isinstance(run_id, str)
        or not run_id
        or not isinstance(signal_name, str)
        or not signal_name
        or not isinstance(raw_exp, str)
        or not raw_exp
    ):
        raise InvalidClaimTokenError("Incomplete workflow claim token payload.")

    try:
        expires_at = karu_date.parse(raw_exp)
    except ValueError as exc:
        raise InvalidClaimTokenError("Invalid expiry timestamp in workflow claim token.") from exc

    if _ensure_utc(now) >= expires_at:
        raise InvalidClaimTokenError("Workflow claim token has expired.")

    return ClaimTokenPayload(run_id=run_id, signal_name=signal_name, expires_at=expires_at)
