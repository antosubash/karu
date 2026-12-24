"""Cryptography errors and redacted Encrypted[T] / Hidden[T] wrapper types."""

from __future__ import annotations

from typing import ClassVar

from karu._internal.errors import KaruError

__all__ = [
    "CryptError",
    "DecryptError",
    "Encrypted",
    "Hidden",
    "InvalidPayloadError",
    "MissingKeyError",
]


class CryptError(KaruError):
    """Base error for Karu encryption, key parsing, and decryption failures."""


class MissingKeyError(CryptError):
    """Raised when no encryption or signing key is configured."""


class InvalidPayloadError(CryptError):
    """Raised when an encrypted envelope is malformed or truncated."""


class DecryptError(CryptError):
    """Raised when ciphertext fails authentication or decoding under all keys."""


class _Redacted[T]:
    """Holds a value that never shows in ``repr()`` or ``str()``."""

    __slots__ = ("_value",)

    def __init__(self, value: T) -> None:
        self._value = value

    @property
    def value(self) -> T:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _Redacted) and type(other) is type(self):
            return bool(self._value == other._value)
        return NotImplemented

    def __repr__(self) -> str:
        return f"{type(self).__name__}('**********')"

    def __str__(self) -> str:
        return "**********"


class Encrypted[T](_Redacted[T]):
    """Wrapper marking encrypted values: redacted repr/str and fail-closed JSON."""

    __slots__ = ()
    __karu_refuse_json__: ClassVar[bool] = True


class Hidden[T](_Redacted[T]):
    """Wrapper marking hidden values: redacted repr/str and log scrubber marker."""

    __slots__ = ()
    __karu_hidden__: ClassVar[bool] = True
