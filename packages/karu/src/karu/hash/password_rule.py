"""Fluent password complexity rule builder."""

from __future__ import annotations

import string

__all__ = ["PasswordRule"]

_SYMBOL_CHARS = frozenset(string.punctuation)


class PasswordRule:
    """Configurable password validation rule returning human-readable failure messages."""

    def __init__(self) -> None:
        self._min_length: int | None = None
        self._max_length: int | None = None
        self._require_letters = False
        self._require_mixed_case = False
        self._require_numbers = False
        self._require_symbols = False

    def min(self, length: int) -> PasswordRule:
        self._min_length = max(0, int(length))
        return self

    def max(self, length: int) -> PasswordRule:
        self._max_length = max(0, int(length))
        return self

    def letters(self) -> PasswordRule:
        self._require_letters = True
        return self

    def mixed_case(self) -> PasswordRule:
        self._require_mixed_case = True
        return self

    def numbers(self) -> PasswordRule:
        self._require_numbers = True
        return self

    def symbols(self) -> PasswordRule:
        self._require_symbols = True
        return self

    def validate(self, value: str) -> list[str]:
        """Validate value and return a list of violation messages (empty when valid)."""
        errors: list[str] = []
        if self._min_length is not None and len(value) < self._min_length:
            errors.append(f"The password must be at least {self._min_length} characters.")
        if self._max_length is not None and len(value) > self._max_length:
            errors.append(f"The password must not exceed {self._max_length} characters.")
        if self._require_letters and not any(ch.isalpha() for ch in value):
            errors.append("The password must contain at least one letter.")
        if self._require_mixed_case and not (
            any(ch.islower() for ch in value) and any(ch.isupper() for ch in value)
        ):
            errors.append("The password must contain both uppercase and lowercase letters.")
        if self._require_numbers and not any(ch.isdigit() for ch in value):
            errors.append("The password must contain at least one number.")
        if self._require_symbols and not any(ch in _SYMBOL_CHARS for ch in value):
            errors.append("The password must contain at least one symbol.")
        return errors
