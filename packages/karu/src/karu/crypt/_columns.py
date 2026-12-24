"""Encrypt and decrypt the text of a database column."""

from __future__ import annotations

from typing import Any

from karu.crypt.types import Encrypted

__all__ = ["decrypt_text", "encrypt_text"]

_DOMAIN = "crypt"


def _plaintext(value: Any, where: str) -> str:
    plain = value.value if isinstance(value, Encrypted) else value
    reveal = getattr(plain, "get_secret_value", None)  # Karu's or Pydantic's SecretStr
    text = reveal() if callable(reveal) else plain
    if isinstance(text, str):
        return text
    raise TypeError(
        f"Cannot store {type(plain).__name__} in encrypted column {where}: encrypted columns "
        "hold strings (str, SecretStr or Encrypted[str]). Serialize other values first "
        "(e.g. karu.jsonlib.dumps(...))."
    )


def encrypt_text(value: Any, encrypter: Any, where: str) -> str:
    """Encrypt the real plaintext of value (unwrapping SecretStr / Encrypted); fail closed."""
    return encrypter.encrypt_string(_plaintext(value, where), domain=_DOMAIN)


def decrypt_text(value: Any, encrypter: Any) -> str:
    """Return the plaintext of a stored value."""
    return encrypter.decrypt_string(str(value), domain=_DOMAIN)
