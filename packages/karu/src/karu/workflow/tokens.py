"""HMAC-SHA256 signed claim tokens and resume links for Karu durable workflows."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu import dates as karu_date
from karu._internal.clock import ensure_utc
from karu._internal.json import decode_json, encode_json_str
from karu.workflow.types import InvalidClaimTokenError, WorkflowError

__all__ = [
    "CLAIM_TOKEN_DOMAIN",
    "RESUME_LINK_DOMAIN",
    "ClaimTokenPayload",
    "ResumeLinkPayload",
    "resolve_claim_sign_keys",
    "sign_claim_token",
    "sign_resume_link",
    "verify_claim_token_raw",
    "verify_resume_link_raw",
]

CLAIM_TOKEN_DOMAIN = "workflow-claim-token"  # noqa: S105
# Its own signing key, so the holder of a link can't use it as a claim token to send another value.
RESUME_LINK_DOMAIN = "workflow-resume-link"
_TOKEN_VERSION = "v1"  # noqa: S105
_MAC_BYTES = 32


@dataclass(frozen=True, slots=True)
class ClaimTokenPayload:
    """Verified payload extracted from a signed workflow resume claim token."""

    run_id: str
    signal_name: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ResumeLinkPayload:
    """Verified contents of a signed link that resumes a run with a fixed value."""

    run_id: str
    signal_name: str
    value: Any
    label: str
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


def resolve_claim_sign_keys(
    app: Any, encrypter: Any = None, *, domain: str = CLAIM_TOKEN_DOMAIN
) -> tuple[bytes, ...]:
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
    keys = tuple(sign_keys(domain=domain))
    if not keys:
        raise WorkflowError("No signing keys available for workflow claim tokens.")
    return keys


def _sign(data: dict[str, Any], expires_at: datetime, keys: Sequence[bytes]) -> str:
    if not keys:
        raise WorkflowError("No signing keys available for workflow claim tokens.")
    payload = encode_json_str({**data, "e": ensure_utc(expires_at).isoformat()})
    b64_payload = _b64url_encode(payload.encode("utf-8"))
    signing_input = f"{_TOKEN_VERSION}.{b64_payload}".encode("ascii")
    mac = hmac.new(keys[0], signing_input, hashlib.sha256).digest()
    return f"{_TOKEN_VERSION}.{b64_payload}.{_b64url_encode(mac)}"


def sign_claim_token(
    run_id: str,
    signal_name: str,
    expires_at: datetime,
    keys: Sequence[bytes],
) -> str:
    """Sign ``(run_id, signal_name, expires_at)`` using the primary HKDF-derived subkey."""
    return _sign({"r": run_id, "s": signal_name}, expires_at, keys)


def sign_resume_link(
    run_id: str,
    signal_name: str,
    value: Any,
    expires_at: datetime,
    keys: Sequence[bytes],
    *,
    label: str,
) -> str:
    """Sign a link token that delivers ``value`` as ``signal_name``."""
    return _sign({"r": run_id, "s": signal_name, "v": value, "l": label}, expires_at, keys)


def _verify(
    token: str, keys: Sequence[bytes], *, now: datetime
) -> tuple[ClaimTokenPayload, dict[str, Any]]:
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

    if ensure_utc(now) >= expires_at:
        raise InvalidClaimTokenError("Workflow claim token has expired.")

    return ClaimTokenPayload(run_id=run_id, signal_name=signal_name, expires_at=expires_at), data


def verify_claim_token_raw(
    token: str,
    keys: Sequence[bytes],
    *,
    now: datetime,
) -> ClaimTokenPayload:
    """Verify HMAC-SHA256 signature (supporting key rotation) and expiry of a claim token."""
    return _verify(token, keys, now=now)[0]


def verify_resume_link_raw(
    token: str, keys: Sequence[bytes], *, now: datetime
) -> ResumeLinkPayload:
    """Verify the signature and expiry of a resume link token and return what it delivers."""
    claims, data = _verify(token, keys, now=now)
    return ResumeLinkPayload(
        run_id=claims.run_id,
        signal_name=claims.signal_name,
        value=data.get("v"),
        label=str(data.get("l") or "Continue"),
        expires_at=claims.expires_at,
    )
