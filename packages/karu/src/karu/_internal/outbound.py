"""Shared helpers for integrations that take plain or wrapped secrets."""

from __future__ import annotations

from karu._internal.json import SecretStr

__all__ = [
    "unwrap_secret",
]


def unwrap_secret(value: str | SecretStr | None) -> str:
    """Return the plain string value for a ``str``, ``SecretStr``, or ``None``."""
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)
