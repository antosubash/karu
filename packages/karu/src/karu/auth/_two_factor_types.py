"""Two-factor authentication credential, setup, and error types."""

from __future__ import annotations

import base64
import hmac
from datetime import datetime
from typing import ClassVar, Literal

from karu._internal.clock import ensure_utc
from karu._internal.errors import HttpError
from karu._internal.json import decode_json, encode_json_str
from karu.auth._qrcode import render_qr_svg
from karu.auth._totp import (
    RECOVERY_CODE_HALF_LEN,
    TOTP_SECRET_BYTES,
    decode_secret,
    generate_recovery_codes,
    generate_secret,
    match_totp,
    otpauth_url,
    totp_code_at,
)
from karu.crypt.encrypter import Encrypter
from karu.dates import now as current_time

__all__ = [
    "TwoFactorCredentials",
    "TwoFactorRequiredError",
    "TwoFactorSetup",
    "generate_two_factor_credentials",
]

_TWO_FACTOR_AAD = b"karu:two-factor"


class TwoFactorRequiredError(HttpError):
    """Raised when password login succeeds for a user who must complete a 2FA challenge."""

    reason = "two-factor-required"
    status_code = 200
    default_detail = "Two-factor authentication required."

    def __init__(self, *, redirect_to: str = "/two-factor-challenge") -> None:
        self.redirect_to = redirect_to
        super().__init__()


class TwoFactorCredentials:
    """Confirmed TOTP secret, replay-protection step, and single-use recovery codes.

    Redacted in ``repr``/``str``/logs and refuses accidental JSON serialization.
    """

    __slots__ = ("_enabled_at", "_last_step", "_payload", "_recovery_codes", "_secret")
    __karu_refuse_json__: ClassVar[bool] = True
    __karu_hidden__: ClassVar[bool] = True

    def __init__(
        self,
        *,
        secret: bytes,
        recovery_codes: list[str],
        enabled_at: datetime,
        last_step: int | None = None,
        payload: str | None = None,
    ) -> None:
        if len(secret) != TOTP_SECRET_BYTES:
            raise ValueError(
                f"TwoFactorCredentials needs a {TOTP_SECRET_BYTES}-byte secret, got {len(secret)}."
            )
        self._secret = bytes(secret)
        self._last_step = last_step
        self._recovery_codes = list(recovery_codes)
        self._enabled_at = ensure_utc(enabled_at)
        self._payload = payload

    @property
    def enabled_at(self) -> datetime:
        """Return the UTC timestamp when two-factor setup was confirmed."""
        return self._enabled_at

    @property
    def payload(self) -> str | None:
        """Return the original encrypted payload read from storage (for compare-and-swap)."""
        return self._payload

    def recovery_codes(self) -> list[str]:
        """Return a fresh copy of the unused recovery codes (empty list when all are spent)."""
        return list(self._recovery_codes)

    def current_code(self, at: datetime | None = None) -> str:
        """Return the 6-digit TOTP code at ``at`` (defaults to ``karu.dates.now()``)."""
        return totp_code_at(self._secret, at)

    def clone(self) -> TwoFactorCredentials:
        return TwoFactorCredentials(
            secret=self._secret,
            recovery_codes=list(self._recovery_codes),
            enabled_at=self._enabled_at,
            last_step=self._last_step,
            payload=self._payload,
        )

    def regenerate_recovery_codes(self) -> None:
        """Replace all recovery codes with a fresh set of eight."""
        self._recovery_codes = generate_recovery_codes()

    def consume(
        self, given: str, *, at: datetime | None = None
    ) -> Literal["authenticator", "recovery"] | None:
        """Verify and consume a TOTP or recovery code with single-use replay protection."""
        cleaned = given.strip()
        step = match_totp(self._secret, cleaned, at=at)
        if step is not None:
            if self._last_step is not None and step <= self._last_step:
                return None
            self._last_step = step
            return "authenticator"

        expected_len = RECOVERY_CODE_HALF_LEN * 2 + 1
        if len(cleaned) != expected_len:
            return None
        lower = cleaned.lower()
        found_idx = -1
        for idx, candidate in enumerate(self._recovery_codes):
            if hmac.compare_digest(candidate, lower) and found_idx == -1:
                found_idx = idx
        if found_idx == -1:
            return None
        del self._recovery_codes[found_idx]
        return "recovery"

    def encrypt(self, encrypter: Encrypter) -> str:
        """Serialize and encrypt these credentials using ``encrypter``."""
        raw = encode_json_str(
            {
                "secret": base64.b64encode(self._secret).decode("ascii"),
                "last_step": self._last_step,
                "recovery_codes": list(self._recovery_codes),
                "enabled_at": self._enabled_at.isoformat(),
            }
        )
        return encrypter.encrypt_string(raw, aad=_TWO_FACTOR_AAD)

    @classmethod
    def decrypt(cls, encrypter: Encrypter, payload: str) -> TwoFactorCredentials:
        """Decrypt and deserialize stored credentials from ``payload``."""
        plaintext = encrypter.decrypt_string(payload, aad=_TWO_FACTOR_AAD)
        data = decode_json(plaintext)
        if not isinstance(data, dict):
            raise ValueError("Invalid two-factor credentials payload.")
        secret = base64.b64decode(str(data["secret"]), validate=True)
        last_step_raw = data.get("last_step")
        last_step = int(last_step_raw) if last_step_raw is not None else None
        codes_raw = data.get("recovery_codes")
        codes = [str(c) for c in codes_raw] if isinstance(codes_raw, list) else []
        enabled_at = datetime.fromisoformat(str(data["enabled_at"]))
        return cls(
            secret=secret,
            recovery_codes=codes,
            enabled_at=enabled_at,
            last_step=last_step,
            payload=payload,
        )

    def __repr__(self) -> str:
        return f"TwoFactorCredentials(enabled_at={self._enabled_at.isoformat()!r}, ...)"

    def __str__(self) -> str:
        return self.__repr__()


class TwoFactorSetup:
    """Pending authenticator setup key and QR code before confirmation."""

    __slots__ = ("_account", "_issuer", "_secret_b32")
    __karu_refuse_json__: ClassVar[bool] = True
    __karu_hidden__: ClassVar[bool] = True

    def __init__(self, *, secret_b32: str, account: str, issuer: str) -> None:
        self._secret_b32 = secret_b32
        self._account = account
        self._issuer = issuer

    @property
    def secret(self) -> str:
        """Return the unpadded Base32 manual setup key."""
        return self._secret_b32

    def otpauth_url(self) -> str:
        """Return the ``otpauth://totp/...`` URI encoded in the QR code."""
        return otpauth_url(issuer=self._issuer, account=self._account, secret_b32=self._secret_b32)

    def qr_code_svg(self) -> str:
        """Render the setup QR code as an inline SVG (minimum 192x192)."""
        return render_qr_svg(self.otpauth_url())

    def current_code(self, at: datetime | None = None) -> str:
        """Return the current 6-digit TOTP code for this pending setup (for tests)."""
        return totp_code_at(decode_secret(self._secret_b32), at)

    def __repr__(self) -> str:
        return "TwoFactorSetup([redacted])"

    def __str__(self) -> str:
        return "TwoFactorSetup([redacted])"


def generate_two_factor_credentials(*, at: datetime | None = None) -> TwoFactorCredentials:
    """Create confirmed two-factor credentials for tests using ``karu.dates.now()``."""
    return TwoFactorCredentials(
        secret=generate_secret(),
        recovery_codes=generate_recovery_codes(),
        enabled_at=current_time() if at is None else at,
    )
