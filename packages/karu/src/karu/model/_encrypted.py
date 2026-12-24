"""Encrypt/decrypt helpers for ``model.encrypted()`` columns (string payloads only)."""

from __future__ import annotations

from typing import Any, get_args, get_origin

from karu.crypt.types import Encrypted
from karu.model._helpers import strip_optional

__all__ = ["decrypt_column_value", "encrypt_column_value"]

_DOMAIN = "crypt"


def _secret_text(value: Any) -> str | None:
    """Return the plaintext of a SecretStr-like value (Karu or Pydantic), else None."""
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        text = getter()
        if isinstance(text, str):
            return text
    return None


def _plaintext(value: Any, where: str) -> str:
    plain = value.value if isinstance(value, Encrypted) else value
    if isinstance(plain, str):
        return plain
    secret = _secret_text(plain)
    if secret is not None:
        return secret
    raise TypeError(
        f"Cannot store {type(plain).__name__} in encrypted column {where}: encrypted columns "
        "hold strings (str, SecretStr or Encrypted[str]). Serialize other values first "
        "(e.g. karu.jsonlib.dumps(...))."
    )


def encrypt_column_value(value: Any, encrypter: Any, where: str) -> str:
    """Encrypt the real plaintext of value (unwrapping SecretStr / Encrypted); fail closed."""
    return encrypter.encrypt_string(_plaintext(value, where), domain=_DOMAIN)


def _wrap_secret(tp: Any, text: str) -> Any:
    if isinstance(tp, type) and callable(getattr(tp, "get_secret_value", None)):
        return tp(text)
    return text


def decrypt_column_value(value: Any, encrypter: Any, raw_type: Any) -> Any:
    """Decrypt value and rewrap it per the field annotation (Encrypted[...] / SecretStr)."""
    text = encrypter.decrypt_string(str(value), domain=_DOMAIN)
    target = strip_optional(raw_type)
    if target is Encrypted or get_origin(target) is Encrypted:
        inner = get_args(target)
        return Encrypted(_wrap_secret(inner[0], text) if inner else text)
    return _wrap_secret(target, text)
