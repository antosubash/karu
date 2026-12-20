"""HKDF-SHA256 + AES-256-GCM authenticated encryption with key rotation."""

from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import Sequence
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from karu._internal.json import SecretStr, decode_json, encode_json_str
from karu._internal.scope import require_app
from karu.crypt.types import DecryptError, InvalidPayloadError, MissingKeyError

_KEY_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16
_ENVELOPE_PREFIX = "v1."

__all__ = [
    "Encrypter",
    "current",
    "decrypt",
    "decrypt_string",
    "encrypt",
    "encrypt_string",
    "generate_key",
]


def generate_key() -> str:
    """Generate a new 256-bit base64-prefixed APP_KEY."""
    return "base64:" + base64.b64encode(secrets.token_bytes(_KEY_BYTES)).decode("ascii")


def _parse_key(raw: str | bytes | SecretStr) -> bytes:
    if isinstance(raw, SecretStr):
        raw = raw.get_secret_value()
    if isinstance(raw, bytes):
        if not raw:
            raise MissingKeyError("Encryption key is missing.")
        if len(raw) != _KEY_BYTES:
            raise ValueError(f"Encryption key must be {_KEY_BYTES} bytes, got {len(raw)}.")
        return raw

    cleaned = raw.strip()
    if not cleaned:
        raise MissingKeyError("Encryption key is missing.")
    if cleaned.startswith("base64:"):
        try:
            decoded = base64.b64decode(cleaned[7:], validate=True)
        except binascii.Error as exc:
            raise ValueError("Invalid base64 encryption key.") from exc
    else:
        decoded = cleaned.encode("utf-8")
    if len(decoded) != _KEY_BYTES:
        hint = (
            "" if cleaned.startswith("base64:") else " (prefix base64-encoded keys with 'base64:')"
        )
        raise ValueError(f"Encryption key must be {_KEY_BYTES} bytes, got {len(decoded)}.{hint}")
    return decoded


def _decode_b64url(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    try:
        return base64.urlsafe_b64decode(encoded + padding)
    except (ValueError, binascii.Error) as exc:
        raise InvalidPayloadError("Encrypted payload is not valid base64url.") from exc


class Encrypter:
    """Domain-separated AES-256-GCM encrypter supporting APP_PREVIOUS_KEYS rotation."""

    def __init__(
        self,
        key: str | bytes | SecretStr,
        previous_keys: Sequence[str | bytes | SecretStr] = (),
    ) -> None:
        self._primary: bytes = _parse_key(key)
        self._previous: tuple[bytes, ...] = tuple(_parse_key(k) for k in previous_keys)
        self._derived: dict[tuple[bytes, str], bytes] = {}

    def _derive(self, master: bytes, domain: str) -> bytes:
        cache_key = (master, domain)
        cached = self._derived.get(cache_key)
        if cached is not None:
            return cached
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=_KEY_BYTES,
            salt=None,
            info=b"karu:" + domain.encode("utf-8"),
        )
        subkey = hkdf.derive(master)
        self._derived[cache_key] = subkey
        return subkey

    def encrypt_bytes(
        self,
        plaintext: bytes,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> str:
        """Encrypt bytes using AES-256-GCM under a domain-separated HKDF subkey."""
        subkey = self._derive(self._primary, domain)
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = AESGCM(subkey).encrypt(nonce, plaintext, aad)
        token = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")
        return _ENVELOPE_PREFIX + token

    def decrypt_bytes(
        self,
        payload: str,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> bytes:
        """Decrypt an envelope produced by encrypt_bytes, trying primary then previous keys."""
        if not payload.startswith(_ENVELOPE_PREFIX):
            raise InvalidPayloadError("Encrypted payload has unsupported or missing prefix.")
        raw = _decode_b64url(payload[len(_ENVELOPE_PREFIX) :])
        if len(raw) < _NONCE_BYTES + _TAG_BYTES:
            raise InvalidPayloadError("Encrypted payload is truncated.")
        nonce = raw[:_NONCE_BYTES]
        ciphertext = raw[_NONCE_BYTES:]
        for master in (self._primary, *self._previous):
            subkey = self._derive(master, domain)
            try:
                return AESGCM(subkey).decrypt(nonce, ciphertext, aad)
            except InvalidTag:
                continue
        raise DecryptError("Failed to decrypt payload with active or previous keys.")

    def encrypt_string(
        self,
        value: str,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> str:
        return self.encrypt_bytes(value.encode("utf-8"), domain=domain, aad=aad)

    def decrypt_string(
        self,
        payload: str,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> str:
        raw = self.decrypt_bytes(payload, domain=domain, aad=aad)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DecryptError("Decrypted payload is not valid UTF-8.") from exc

    def encrypt(
        self,
        obj: Any,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> str:
        return self.encrypt_string(encode_json_str(obj), domain=domain, aad=aad)

    def decrypt(
        self,
        payload: str,
        *,
        domain: str = "crypt",
        aad: bytes | None = None,
    ) -> Any:
        raw_json = self.decrypt_string(payload, domain=domain, aad=aad)
        try:
            return decode_json(raw_json)
        except ValueError as exc:
            raise DecryptError("Decrypted payload is not valid JSON.") from exc

    def sign_keys(self, *, domain: str = "signed-url") -> tuple[bytes, ...]:
        """Return HKDF-derived signing subkeys for active and previous master keys."""
        return tuple(self._derive(master, domain) for master in (self._primary, *self._previous))


def current() -> Encrypter:
    """Return the active App's Encrypter."""
    app = require_app("crypt.current")
    existing = getattr(app, "encrypter", None)
    if existing is not None:
        return existing
    app_cfg = app.config.app
    return Encrypter(app_cfg.key, app_cfg.previous_keys)


def encrypt_string(value: str, *, domain: str = "crypt", aad: bytes | None = None) -> str:
    return current().encrypt_string(value, domain=domain, aad=aad)


def decrypt_string(payload: str, *, domain: str = "crypt", aad: bytes | None = None) -> str:
    return current().decrypt_string(payload, domain=domain, aad=aad)


def encrypt(obj: Any, *, domain: str = "crypt", aad: bytes | None = None) -> str:
    return current().encrypt(obj, domain=domain, aad=aad)


def decrypt(payload: str, *, domain: str = "crypt", aad: bytes | None = None) -> Any:
    return current().decrypt(payload, domain=domain, aad=aad)
