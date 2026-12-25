"""Naming the accepted values in an error about a setting."""

from __future__ import annotations

from collections.abc import Iterable

__all__ = ["one_of"]


def one_of(choices: Iterable[str]) -> str:
    """``a, b, c``, sorted."""
    return ", ".join(sorted(choices))
