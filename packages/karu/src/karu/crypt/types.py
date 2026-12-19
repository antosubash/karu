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


class Encrypted[T]:
    """Wrapper marking encrypted values: redacted repr/str and fail-closed JSON."""

    __slots__ = ("_value",)
    __karu_refuse_json__: ClassVar[bool] = True

    def __init__(self, value: T) -> None:
        self._value = value

    @property
    def value(self) -> T:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Encrypted):
            return bool(self._value == other._value)
        return NotImplemented

    def __repr__(self) -> str:
        return "Encrypted('**********')"

    def __str__(self) -> str:
        return "**********"


class Hidden[T]:
    """Wrapper marking hidden values: redacted repr/str and log scrubber marker."""

    __slots__ = ("_value",)
    __karu_hidden__: ClassVar[bool] = True

    def __init__(self, value: T) -> None:
        self._value = value

    @property
    def value(self) -> T:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Hidden):
            return bool(self._value == other._value)
        return NotImplemented

    def __repr__(self) -> str:
        return "Hidden('**********')"

    def __str__(self) -> str:
        return "**********"
