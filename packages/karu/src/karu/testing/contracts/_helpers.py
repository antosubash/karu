"""Shared assertion helper for Karu reusable contract test suites."""

from __future__ import annotations

__all__ = ["require_capability"]


def require_capability(cond: bool, message: str) -> None:
    """Raise AssertionError with ``message`` when a contract condition fails."""
    if not cond:
        raise AssertionError(message)
