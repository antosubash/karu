"""Decrypt ``model.encrypted()`` columns into the type of their field."""

from __future__ import annotations

from typing import Any, get_args, get_origin

from karu.crypt._columns import decrypt_text
from karu.crypt.types import Encrypted
from karu.model._helpers import strip_optional

__all__ = ["decrypt_column_value"]


def _wrap_secret(tp: Any, text: str) -> Any:
    if isinstance(tp, type) and callable(getattr(tp, "get_secret_value", None)):
        return tp(text)
    return text


def decrypt_column_value(value: Any, encrypter: Any, raw_type: Any) -> Any:
    """Decrypt value and rewrap it per the field annotation (Encrypted[...] / SecretStr)."""
    text = decrypt_text(value, encrypter)
    target = strip_optional(raw_type)
    if target is Encrypted or get_origin(target) is Encrypted:
        inner = get_args(target)
        return Encrypted(_wrap_secret(inner[0], text) if inner else text)
    return _wrap_secret(target, text)
