"""RFC 6238 TOTP generation/verification and single-use recovery codes."""

from __future__ import annotations

import base64
import hmac
import secrets
from datetime import datetime
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.twofactor.hotp import HOTP

from karu.dates import now as current_time

__all__ = [
    "RECOVERY_CODE_COUNT",
    "RECOVERY_CODE_HALF_LEN",
    "TOTP_DIGITS",
    "TOTP_PERIOD",
    "TOTP_SECRET_BYTES",
    "TOTP_WINDOW",
    "decode_secret",
    "encode_secret",
    "generate_recovery_codes",
    "generate_secret",
    "match_totp",
    "otpauth_url",
    "totp_code_at",
    "totp_step",
]

TOTP_SECRET_BYTES = 20
TOTP_PERIOD = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1
RECOVERY_CODE_COUNT = 8
RECOVERY_CODE_HALF_LEN = 5
_RECOVERY_ALPHABET = "0123456789abcdef"


def generate_secret() -> bytes:
    """Return 20 cryptographically random bytes for a TOTP shared secret."""
    return secrets.token_bytes(TOTP_SECRET_BYTES)


def encode_secret(secret: bytes) -> str:
    """Encode raw secret bytes as an unpadded uppercase Base32 string."""
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def decode_secret(secret_b32: str) -> bytes:
    """Decode an unpadded or padded Base32 TOTP secret string."""
    cleaned = secret_b32.strip().upper().replace(" ", "")
    padding = (-len(cleaned)) % 8
    raw = base64.b32decode(cleaned + ("=" * padding), casefold=True)
    if len(raw) != TOTP_SECRET_BYTES:
        raise ValueError(f"Expected {TOTP_SECRET_BYTES}-byte TOTP secret, got {len(raw)} bytes.")
    return raw


def totp_step(at: datetime | None = None, *, period: int = TOTP_PERIOD) -> int:
    """Return the integer TOTP time step for ``at`` (defaults to ``karu.dates.now()``)."""
    ts = int((current_time() if at is None else at).timestamp())
    return ts // period


def _hotp(secret: bytes, counter: int, *, digits: int = TOTP_DIGITS) -> str:
    return HOTP(secret, digits, hashes.SHA1()).generate(counter).decode("ascii")  # noqa: S303


def totp_code_at(secret: bytes, at: datetime | None = None) -> str:
    """Return the 6-digit TOTP code for ``secret`` at ``at`` (defaults to ``karu.dates.now()``)."""
    return _hotp(secret, totp_step(at))


def match_totp(
    secret: bytes,
    given: str,
    *,
    at: datetime | None = None,
    window: int = TOTP_WINDOW,
) -> int | None:
    """Return the matched time step if ``given`` matches within ±``window`` steps, else None."""
    cleaned = given.strip()
    if len(cleaned) != TOTP_DIGITS or not cleaned.isascii() or not cleaned.isdigit():
        return None
    base_step = totp_step(at)
    matched: int | None = None
    for delta in range(-window, window + 1):
        step = base_step + delta
        if step < 0:
            continue
        expected = _hotp(secret, step)
        if hmac.compare_digest(expected, cleaned) and matched is None:
            matched = step
    return matched


def generate_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """Generate ``count`` single-use recovery codes formatted as ``xxxxx-xxxxx``."""
    codes: list[str] = []
    for _ in range(count):
        left = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_HALF_LEN))
        right = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_HALF_LEN))
        codes.append(f"{left}-{right}")
    return codes


def otpauth_url(*, issuer: str, account: str, secret_b32: str) -> str:
    """Build a standard ``otpauth://totp/...`` URI for authenticator apps."""
    enc_issuer = quote(issuer, safe="")
    enc_account = quote(account, safe="")
    return f"otpauth://totp/{enc_issuer}:{enc_account}?secret={secret_b32}&issuer={enc_issuer}"
